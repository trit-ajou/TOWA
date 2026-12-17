"""Text-removal inpaint stage, provider-agnostic.

The provider (stage_config["provider"]) edits the whole page in one call; this stage
keeps that raw output as its own artifact and builds the UI's transparent inpainting
layer from it with the planning masks (see inpaint_compositing).
"""
from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
import json
from typing import Optional

from PIL import Image

from ..adapters.callable import CallableModelAdapter
from ..contracts.artifacts import ArtifactDescriptor
from ..contracts.credentials import BillingMode, CredentialSource
from ..contracts.inpaint_tasks import inpaint_tasks_payload_from_mapping
from ..contracts.models import ResourceProfile, StageKind, StageManifest
from ..contracts.stages import ExecutionMode, StageReport, StageRequest, StageResponse, StageStatus
from ..models.registry import ModelRegistry
from ..providers import BUILTIN_PROVIDERS, Capability, ImageEditRequest, ProviderRegistry
from .inpaint_artifacts import (
    failed_response,
    file_path_from_uri,
    patches_for_inpainting_layer,
    write_inpainted_bitmap,
    write_provider_output_bitmap,
)
from .inpaint_compositing import (
    build_composite_mask,
    build_diff_overlay_image,
    TextDetector,
    cleanup_residual_text,
    composite_mask_mode,
    normalize_generated_page_size,
    output_mask_dilate_radius,
)
from .inpaint_registration import align_page

INPAINT_MODEL_ID = "builtin.inpaint"
INPAINT_DEFAULT_PROMPT = (
    "Use the provided manga page as the source image. "
    "The primary objective is to erase existing lettering completely. "
    "Remove every visible source text glyph, speech balloon text, caption, handwritten mark, and sound effect. "
    "Leave no readable characters, no text strokes, and no ghosted remnants. "
    "Fill removed text areas with clean balloon interiors, paper tone, screentone, lineart, or background texture "
    "that matches the surrounding artwork. Do not add any new text or symbols. "
    "Preserve composition, character art, panel borders, and the rest of the page as faithfully as possible, "
    "but if preservation conflicts with removing text, text removal wins."
)


def build_inpaint_manifest() -> StageManifest:
    return StageManifest(
        model_id=INPAINT_MODEL_ID,
        adapter_id="adapter.builtin.inpaint",
        stage_kind=StageKind.INPAINT,
        required_artifact_kinds=["bitmap"],
        produced_artifact_kinds=["bitmap"],
        supported_modes=[ExecutionMode.LOCAL, ExecutionMode.SAAS],
        allowed_credential_sources=[
            CredentialSource.USER_PERSONAL_PERSISTED,
            CredentialSource.USER_PERSONAL_SESSION,
            CredentialSource.PLATFORM_MANAGED,
            # Codex CLI runs on the machine's own login.
            CredentialSource.WORKER_IDENTITY,
        ],
        billing_modes=[BillingMode.USER_DIRECT, BillingMode.PLATFORM_CREDIT],
        resource_profile=ResourceProfile(cpu_threads=1, memory_mb=1024, gpu_required=False, latency_tier="network"),
        custom_model=False,
        priority=50,
        display_name="Inpaint (provider image edit)",
        tags=["builtin", "inpaint"],
    )


def build_inpaint_adapter() -> CallableModelAdapter:
    return CallableModelAdapter.from_import_path(
        build_inpaint_manifest(),
        import_path="model_engine.builtin_models.inpaint:inpaint_handler",
    )


def register_inpaint_model(registry: ModelRegistry) -> str:
    registry.register(build_inpaint_adapter())
    return INPAINT_MODEL_ID


def inpaint_handler(request: StageRequest) -> StageResponse:
    return run_inpaint(request)


def run_inpaint(
    request: StageRequest,
    *,
    providers: Optional[ProviderRegistry] = None,
    detect_text: Optional[TextDetector] = None,
) -> StageResponse:
    started_at = datetime.now(timezone.utc)
    provider_id = request.stage_config.get("provider")
    if not isinstance(provider_id, str) or not provider_id:
        raise ValueError("Inpaint stage requires stage_config.provider")
    # Looked up at call time so tests can swap the module-level registry.
    spec = (providers or BUILTIN_PROVIDERS).require(provider_id, Capability.IMAGE_EDIT)
    image_edit = spec.image_edit
    assert image_edit is not None
    model_name = request.stage_config.get("model_name") or image_edit.default_model
    target_layer_id = str(request.stage_config.get("target_layer_id", "layer_inpainting"))

    tasks_payload = _try_resolve_inpaint_tasks(request)
    use_mask = tasks_payload is not None and len(tasks_payload.tasks) > 0
    if use_mask:
        base_artifact = request.artifacts[tasks_payload.source_artifact_ref]
    else:
        input_ref = str(request.stage_config.get("input_artifact_ref", ""))
        base_artifact = request.artifacts.get(input_ref) or _resolve_first_bitmap_artifact(request)
    base_image = Image.open(file_path_from_uri(base_artifact.uri)).convert("RGBA")

    credential = request.resolved_credentials.get("primary_provider")
    api_key = credential.secret("api_key") if credential is not None else None
    prompt = _build_inpaint_prompt(_resolve_inpaint_prompt(request), base_image.size)
    warnings: list[str] = []
    resize_warning: Optional[str] = None

    try:
        page_png = BytesIO()
        base_image.save(page_png, format="PNG")
        generated_bytes = image_edit.edit(
            ImageEditRequest(image_png=page_png.getvalue(), prompt=prompt, model=model_name),
            api_key=api_key,
        )
        generated_page = Image.open(BytesIO(generated_bytes)).convert("RGBA")
        generated_page, resize_warning = normalize_generated_page_size(generated_page, base_image.size)
        if resize_warning is not None:
            warnings.append(resize_warning)
        provider_output_artifact = write_provider_output_bitmap(request, generated_page, provider_id)

        diff_metrics: dict[str, str | int | float] = {}
        cleanup_metrics: dict[str, str | int | float] = {}
        registration_metrics = {}
        if use_mask:
            composite_mask = build_composite_mask(request, tasks_payload, base_image.size)
            generated_page, registration_metrics = align_page(base_image, generated_page, composite_mask)
            generated_page, cleanup_metrics, cleanup_warning = cleanup_residual_text(
                request, generated_page, composite_mask, detect_text or _detect_text_with_craft
            )
            if cleanup_warning is not None:
                warnings.append(cleanup_warning)
            edited_image = _initial_inpainting_canvas(request, base_image, target_layer_id)
            edited_image.paste(generated_page, (0, 0), composite_mask)
            mask_mode = composite_mask_mode(request)
        else:
            edited_image, diff_metrics, diff_warning = build_diff_overlay_image(request, base_image, generated_page)
            if diff_warning is not None:
                warnings.append(diff_warning)
            mask_mode = "pixel_diff"
    except Exception as exc:
        return failed_response(
            request,
            started_at=started_at,
            edited_image=Image.new("RGBA", base_image.size, color=(0, 0, 0, 0)),
            tasks_payload=tasks_payload,
            model_name=str(model_name or ""),
            provider_name=provider_id,
            error=exc,
        )

    output_artifact = write_inpainted_bitmap(request, edited_image, target_layer_id)
    metrics: dict[str, str | int | float] = {
        "provider": provider_id,
        "model_name": str(model_name or ""),
        "task_count": len(tasks_payload.tasks) if tasks_payload else 0,
        "target_layer_id": target_layer_id,
        "provider_call_mode": "full_page_single_call",
        "composite_mask_mode": mask_mode,
        "provider_output_size": f"{generated_page.width}x{generated_page.height}",
        "base_image_size": f"{base_image.width}x{base_image.height}",
        "prompt_output_size": f"{base_image.width}x{base_image.height}",
        "provider_output_resized": "yes" if resize_warning is not None else "no",
        "provider_reference_image_count": 1,
        "provider_mask_guide": "no",
        "output_mask_dilate_radius": output_mask_dilate_radius(request),
    }
    metrics.update(diff_metrics)
    metrics.update(registration_metrics)
    metrics.update(cleanup_metrics)
    return StageResponse(
        schema_version=request.schema_version,
        stage_name=request.stage_name,
        stage_run_id=request.stage_run_id,
        status=StageStatus.SUCCEEDED,
        patches=patches_for_inpainting_layer(request, output_artifact.artifact_ref, target_layer_id, provider_id),
        artifacts={
            provider_output_artifact.artifact_ref: provider_output_artifact,
            output_artifact.artifact_ref: output_artifact,
        },
        stage_report=StageReport(
            stage_name=request.stage_name,
            stage_run_id=request.stage_run_id,
            status=StageStatus.SUCCEEDED,
            input_refs=sorted(request.artifacts.keys()),
            output_refs=[provider_output_artifact.artifact_ref, output_artifact.artifact_ref],
            warnings=warnings,
            metrics=metrics,
            provider=request.credential_bindings.get("primary_provider"),
            started_at=started_at,
            finished_at=datetime.now(timezone.utc),
        ),
    )


def _try_resolve_inpaint_tasks(request: StageRequest) -> Optional[object]:
    """Planning output when the job ran detection; None for bitmap-only inpaint."""
    preferred_ref = request.stage_config.get("inpaint_tasks_ref")
    if isinstance(preferred_ref, str):
        artifact = request.artifacts.get(preferred_ref)
        if artifact is None:
            raise KeyError(f"Configured inpaint_tasks_ref not found: {preferred_ref}")
    else:
        artifact = next((a for a in request.artifacts.values() if a.kind == "inpaint_tasks"), None)
        if artifact is None:
            return None
    return inpaint_tasks_payload_from_mapping(
        json.loads(file_path_from_uri(artifact.uri).read_text(encoding="utf-8"))
    )


def _resolve_inpaint_prompt(request: StageRequest) -> str:
    return str(request.stage_config.get("prompt") or INPAINT_DEFAULT_PROMPT)


def _resolve_first_bitmap_artifact(request: StageRequest) -> ArtifactDescriptor:
    for artifact in request.artifacts.values():
        if artifact.kind == "bitmap":
            return artifact
    raise ValueError("Inpaint requires at least one bitmap artifact")


def _build_inpaint_prompt(base_prompt: str, image_size: tuple[int, int]) -> str:
    width, height = image_size
    return (
        f"{base_prompt}\n\n"
        "Output constraint: preserve the exact source canvas size and aspect ratio. "
        f"The output image must be exactly {width}x{height} pixels. "
        "Do not crop, pad, rotate, stretch, zoom, or change the page scale."
    )


def _initial_inpainting_canvas(
    request: StageRequest,
    base_image: Image.Image,
    target_layer_id: str,
) -> Image.Image:
    existing_layer = request.document.get_layer(target_layer_id)
    if existing_layer and existing_layer.source_ref:
        descriptor = request.artifacts.get(existing_layer.source_ref)
        if descriptor is not None:
            return Image.open(file_path_from_uri(descriptor.uri)).convert("RGBA")
    return Image.new("RGBA", base_image.size, color=(0, 0, 0, 0))


def _detect_text_with_craft(page: Image.Image) -> list[list[tuple[float, float]]]:
    # Imported lazily: CRAFT pulls in torch, which only the inference images install.
    from .craft_text_detection import detect_text_polygons

    return detect_text_polygons(page)

"""Collect one immutable model output per input, independently from scoring."""

import argparse
import hashlib
import json
from pathlib import Path
from threading import Event, Thread
from time import monotonic

from PIL import Image

from model_engine.builtin_models.inpaint import (
    INPAINT_DEFAULT_PROMPT,
    _build_inpaint_prompt,
)
from model_engine.providers import ImageEditRequest
from model_engine.providers.image_edit.factchat import edit_with_factchat
from model_engine.scripts.provider_cli import provider_api_key


def fingerprint(data, model, prompt):
    return hashlib.sha256(json.dumps([model, prompt]).encode() + data).hexdigest()


def request_info(source, model):
    with Image.open(source) as page:
        prompt = _build_inpaint_prompt(INPAINT_DEFAULT_PROMPT, page.size)
    data = source.read_bytes()
    return fingerprint(data, model, prompt), ImageEditRequest(
        image_png=data, prompt=prompt, model=model
    )


def collect(source, root, model, key):
    target = root / "provider_outputs" / source.parent.name
    target.mkdir(parents=True, exist_ok=True)
    digest, request = request_info(source, model)
    record = target / "request.json"
    result = target / "raw.png"
    if record.exists():
        saved = json.loads(record.read_text())
        if (
            saved["fingerprint"] != digest
            or saved["sha256"] != hashlib.sha256(result.read_bytes()).hexdigest()
        ):
            raise ValueError(f"Changed input, settings or output for {target}")
        return
    if result.exists():
        raise ValueError(f"Unconfirmed output in {target}")
    start = monotonic()
    stop = Event()

    def heartbeat():
        while not stop.wait(20):
            print(source.parent.name, round(monotonic() - start), "s", flush=True)

    Thread(target=heartbeat, daemon=True).start()
    try:
        data = edit_with_factchat(request, api_key=key)
    finally:
        stop.set()
    with result.open("xb") as out:
        out.write(data)
    with Image.open(result) as image:
        size = image.size
        image.verify()
    record.write_text(
        json.dumps(
            dict(
                model=model,
                prompt=request.prompt,
                fingerprint=digest,
                sha256=hashlib.sha256(data).hexdigest(),
                seconds=monotonic() - start,
                size=size,
            ),
            indent=2,
        )
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--model", required=True)
    parser.add_argument("--group", required=True, choices=["real", "synthetic"])
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    sources = sorted((args.root / "dataset").glob(args.group + "-*/input.png"))[: args.limit]
    if not sources:
        parser.error("No inputs")
    key = provider_api_key("factchat")
    for i, source in enumerate(sources, 1):
        print(f"[{i}/{len(sources)}] {source.parent.name}", flush=True)
        collect(source, args.root, args.model, key)


if __name__ == "__main__":
    main()

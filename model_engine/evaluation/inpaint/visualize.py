"""Aggregate paired observations and publish a portable, offline comparison."""

import argparse
import base64
import csv
import json
from collections import defaultdict
from html import escape
from pathlib import Path
from statistics import mean

METHODS = {
    "raw": "모델 원출력",
    "telea": "텔레아 단독",
    "composite": "마스크 합성",
    "legacy": "기존 토와",
    "selective": "자동 정합 + 선택 후처리",
}
TYPES = {
    "all": "전체",
    "plain": "단색",
    "gradient": "명암",
    "tone": "스크린톤",
    "line": "선화",
    "complex": "복잡한 그림",
}
METRICS = (
    "mae",
    "ssim",
    "full",
    "outside",
    "residual",
    "iou",
    "seam",
    "clean_seam",
    "generation_s",
    "redetection_s",
)


def summarize(rows):
    groups = defaultdict(list)
    for row in rows:
        if row["category"] == "real":
            groups["real"].append(row)
        else:
            for category in ("all", row["category"]):
                groups[row["mode"] + "/" + category].append(row)
    summary = {}
    for key, group in groups.items():
        result = {}
        for name in sorted({r["method"] for r in group}):
            samples = [r for r in group if r["method"] == name]
            stats = {"n": len(samples)}
            for field in METRICS:
                values = [r[field] for r in samples if r.get(field) is not None]
                stats[field] = mean(values) if values else None
                stats[field + "_n"] = len(values)
            result[name] = stats
        summary[key] = {"methods": result}
        if key == "real":
            continue
        pairs = defaultdict(dict)
        for row in group:
            pairs[row["page"], row["sample"]][row["method"]] = row["mae"]
        for other in ("legacy", "telea", "composite"):
            if other not in result:
                continue
            gaps = [p["selective"] - p[other] for p in pairs.values()]
            summary[key]["selective_vs_" + other] = [
                sum(x < 0 for x in gaps),
                sum(x == 0 for x in gaps),
                sum(x > 0 for x in gaps),
            ]
    return summary


def number(x, percent=False):
    if x is None:
        return "—"
    return f"{x:.2%}" if percent else f"{x:.4f}"


def table(group, real=False):
    columns = {
        "full": "전체 구조 유사도",
        "outside": "영역 밖 변경률",
        "residual": "재검출 면적비",
        "seam": "경계 밝기 차",
    }
    if not real:
        columns = {"mae": "획 내부 절대 오차", "ssim": "획 중심 구조 유사도", **columns}
    header = "".join(f"<th>{v}</th>" for v in columns.values())
    rows = ""
    for name, title in METHODS.items():
        stats = group["methods"][name]
        cells = "".join(f"<td>{number(stats[k], k in ('outside', 'residual'))}</td>" for k in columns)
        rows += f"<tr><th>{title}</th>{cells}</tr>"
    return f"<div><table><tr><th>처리 방식</th>{header}</tr>{rows}</table></div>"


def render(root, summary, pages, model):
    real = summary["real"]
    body = [
        f"<h1>글자 아래의 그림은 얼마나 복원됐을까?</h1><p>{escape(model)} · 실제 원고 {real['methods']['raw']['n']}쪽 · 합성 배경 {summary['oracle/all']['methods']['raw']['n']}개</p>",
        "<h2>실제 원고에서 원화 보존</h2><p>원문이 있는 페이지와 비교했다. 전체 구조 유사도가 높아도 글자가 남을 수 있다. 재검출 면적비는 원래 검출 면적 대비 남은 검출 면적이며 낮을수록 좋다.</p>",
        table(real, True),
    ]
    for mode, title in (("oracle", "정답 획을 알려준 경우"), ("detected", "실제로 검출한 경우")):
        group = summary[mode + "/all"]
        body.extend(
            [
                f"<h2>{title}</h2>",
                "<p>글자를 넣기 전 그림이 정답이다. 절대 오차는 낮을수록, 구조 유사도는 높을수록 좋다. 각 칸의 점수에 같은 가중치를 줬다.</p>",
                table(group),
            ]
        )
        stats = group["methods"]["selective"]
        body.append(
            f"<p>검출 영역과 정답 사각형의 평균 교집합 비율은 {stats['iou']:.3f}입니다. 재검출 면적비를 계산할 수 있는 샘플은 {stats['residual_n']}개입니다. 최초 검출과 정답이 겹치지 않으면 이 비율에서 제외합니다.</p>"
        )
        body.append(
            "<h3>배경별 평균 절대 오차</h3><div><table><tr><th>배경</th>"
            + "".join(f"<th>{s}</th>" for s in METHODS.values())
            + "<th>기존 대비 승 / 무 / 패</th></tr>"
        )
        for key, label in TYPES.items():
            row = summary[mode + "/" + key]
            cells = "".join(f"<td>{row['methods'][name]['mae']:.2f}</td>" for name in METHODS)
            wins = " / ".join(map(str, row["selective_vs_legacy"]))
            body.append(f"<tr><th>{label}</th>{cells}<td>{wins}</td></tr>")
        body.append("</table></div>")
    body.append(
        "<h2>직접 비교</h2><p>이미지를 누르면 원본 크기로 열립니다. 합성 이미지의 행은 위에서부터 단색, 명암, 스크린톤, 선화, 복잡한 그림입니다. 왼쪽은 가로쓰기, 오른쪽은 세로쓰기입니다.</p>"
    )
    images = {}
    for page in sorted(pages, reverse=True):
        data = root / "dataset" / page
        out = root / "predictions" / page
        synthetic = page.startswith("synthetic")
        for mode in ["oracle", "detected"] if synthetic else ["detected"]:
            title = (
                ("합성" if synthetic else "원고")
                + " "
                + page[-2:]
                + (" · 정답 영역" if mode == "oracle" else " · 검출 영역")
            )
            body.append(f"<details><summary>{title}</summary><section>")
            files = [("입력", data / "input.png"), ("처리 마스크", out / f"{mode}-mask.png")]
            if synthetic:
                files.insert(0, ("정답", data / "clean.png"))
            for label, path in files + [
                (label, out / f"{mode}-{key}.png") for key, label in METHODS.items()
            ]:
                k = str(path.relative_to(root))
                if k not in images:
                    images[k] = base64.b64encode(path.read_bytes()).decode()
                body.append(
                    f'<figure><figcaption>{label}</figcaption><img loading="lazy" alt="{label}" data-src="{k}"></figure>'
                )
            body.append("</section></details>")
    html = (
        """<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>토와 그림 복원 실험</title><style>
body{font:16px/1.65 system-ui;color:#1a302f;max-width:1100px;margin:auto;padding:4vw;word-break:keep-all}
h1{font-size:clamp(27px,4vw,46px);letter-spacing:-.05em}h2{margin-top:48px;border-top:2px solid;padding-top:16px}p{color:#52615f}div{overflow:auto}
table{width:100%;border-collapse:collapse;white-space:nowrap;font-variant-numeric:tabular-nums}td,th{padding:10px;text-align:right;border-bottom:1px solid #dbe5e4}
th:first-child{text-align:left}tr:first-child{background:#e7f3ef}summary{cursor:pointer;padding:12px 0;border-bottom:1px solid #ddd;font-weight:bold}
section{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,250px),1fr));gap:14px}
figure{margin:0}img{width:100%;cursor:zoom-in;border:1px solid #ddd}dialog{max-width:94vw;max-height:90vh;padding:0}dialog img{width:auto;display:block;cursor:zoom-out}
</style><body>"""
        + "".join(body)
        + """<dialog><img alt="확대 보기"></dialog><script>
const images="""
        + json.dumps(images)
        + """,dlg=document.querySelector('dialog');
for(const el of document.querySelectorAll('details'))el.ontoggle=()=>{if(el.open)for(const img of el.querySelectorAll('img')){
if(!img.src)img.src='data:image/png;base64,'+images[img.dataset.src];
img.onclick=()=>{dlg.querySelector('img').src=img.src;dlg.showModal()}}};
dlg.onclick=()=>dlg.close();</script></body></html>"""
    )
    (root / "report.html").write_text(html)


def publish(root):
    pages = sorted(p.name for p in (root / "dataset").iterdir() if p.is_dir())
    rows = []
    for page in pages:
        group = json.loads((root / "predictions" / page / "metrics.json").read_text())
        modes = ["detected"] if page.startswith("real") else ["oracle", "detected"]
        expected = {
            (m, n, k) for m in modes for n in range(1 if len(modes) == 1 else 10) for k in METHODS
        }
        if (
            len(group) != len(expected)
            or {(r["mode"], r["sample"], r["method"]) for r in group} != expected
        ):
            raise ValueError(f"Incomplete metrics for {page}")
        rows.extend(group)
    models = {r["model"] for r in rows}
    if len(models) != 1:
        raise ValueError("Use one model per experiment")
    summary = summarize(rows)
    if "real" not in summary or "oracle/all" not in summary:
        raise ValueError("Both real and synthetic groups are required")
    (root / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False))
    with (root / "results.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    render(root, summary, pages, models.pop())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    publish(parser.parse_args().root)

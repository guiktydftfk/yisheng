"""下载嵌入检索所需的 wheel 与模型（不经过 pip）。

用法：
    python scripts/fetch_embed_model.py

产物：
    .tooling/site/                       numpy / onnxruntime / tokenizers 解压后的包
    .tooling/models/bge-small-zh-xenova/ model_quantized.onnx + tokenizer.json

启用：
    $env:YISHENG_EMBED='1'
    $env:YISHENG_EMBED_DIR='<仓库>/.tooling/models/bge-small-zh-xenova'
    $env:PYTHONPATH='<仓库>/.tooling/site;<仓库>/src'

为什么要自己解压 wheel：pip 会把文件写进临时目录，沙箱环境会拒绝。
wheel 本质是 zip，解压后加进 sys.path 即可。
"""

from __future__ import annotations

import json
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / ".tooling" / "site"
WHEELS = ROOT / ".tooling" / "wheels"
MODEL_DIR = ROOT / ".tooling" / "models" / "bge-small-zh-xenova"

PY = "cp312"
PLAT = "win_amd64"
PYPI = "https://pypi.org/pypi/{name}/json"
REPO = "Xenova/bge-small-zh-v1.5"
BASES = (f"https://huggingface.co/{REPO}/resolve/main", f"https://hf-mirror.com/{REPO}/resolve/main")


def _get(url: str, timeout: int = 300) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "yisheng-fetch"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def fetch_wheel(name: str) -> None:
    data = json.loads(_get(PYPI.format(name=name), 60))
    version = data["info"]["version"]
    for item in data["releases"].get(version) or []:
        filename = item["filename"]
        ok_py = PY in filename or "abi3" in filename or "py3" in filename
        if filename.endswith(".whl") and ok_py and PLAT in filename:
            target = WHEELS / filename
            WHEELS.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                print(f"  下载 {filename} …")
                target.write_bytes(_get(item["url"]))
            SITE.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(target) as archive:
                archive.extractall(SITE)
            print(f"  解压 {filename} → {SITE}")
            return
    raise SystemExit(f"没有找到 {name} 的 {PY}/{PLAT} wheel")


def fetch_model_file(name: str) -> None:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    target = MODEL_DIR / Path(name).name
    if target.exists():
        print(f"  已存在 {target.name}")
        return
    for base in BASES:
        try:
            print(f"  下载 {name} …")
            target.write_bytes(_get(f"{base}/{name}"))
            print(f"  完成 {target.name}")
            return
        except Exception as exc:  # noqa: BLE001
            print(f"  失败 {base.split('/')[2]}: {type(exc).__name__}")
    raise SystemExit(f"模型文件下载失败: {name}")


def main() -> int:
    for name in ("numpy", "onnxruntime", "tokenizers"):
        fetch_wheel(name)
    fetch_model_file("tokenizer.json")
    fetch_model_file("onnx/model_quantized.onnx")
    print("\n  完成。设置环境变量后即可启用：")
    print("    YISHENG_EMBED=1")
    print(f"    YISHENG_EMBED_DIR={MODEL_DIR}")
    print(f"    PYTHONPATH={SITE};{ROOT / 'src'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

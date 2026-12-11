# imgtools — làm nét (Real-ESRGAN) và tách nền (rembg) cho ảnh minh họa

Hai công cụ chạy trong môi trường riêng `cache/imgtools-venv`, **không** cài vào `.venv` chính.
Worktree dùng chung `cache/` của checkout chính qua `shared_repo_root` (như FLUX).
Bác sĩ đồng ý cài ngày 2026-12-11 (3D.57). Mọi thứ dưới `cache/` không vào Git.

| Thành phần | Nguồn chính thức | Nơi đặt |
| --- | --- | --- |
| `realesrgan-ncnn-vulkan.exe` (+ `vcomp140*.dll`) | GitHub release `xinntao/Real-ESRGAN` v0.2.5.0, `realesrgan-ncnn-vulkan-20220424-windows.zip` (SHA256 `ABC02804E17982A3BE33675E4D471E91EA374E65B70167ABC09E31ACB412802D`) | `cache/imgtools/realesrgan-ncnn-vulkan/` |
| Trọng số Real-ESRGAN ncnn (`realesrgan-x4plus`, `realesrgan-x4plus-anime`, `realesr-animevideov3-x2/x3/x4`) | cùng file zip, thư mục `models/` | `cache/models/realesrgan/` |
| `rembg[gpu]` 2.0.91 + `onnxruntime-gpu[cuda,cudnn]` 1.32.0 (CUDA 13, cuDNN 9 qua wheel `nvidia-*`) | PyPI | `cache/imgtools-venv` (Python 3.11) |
| Trọng số rembg (`birefnet-general`, `isnet-general-use`, ...) | GitHub release `danielgatis/rembg` (rembg tự tải, kiểm checksum) | `cache/models/rembg/models/<tên>/<tên>.onnx` |

Bản ncnn-vulkan chạy bằng Vulkan nên không cần PyTorch; rembg dùng CUDA của onnxruntime.

## Cài đặt (PowerShell, từ checkout chính `E:\Protect Your Health`)

```powershell
$cache = Join-Path (Resolve-Path .) 'cache'
# 1. Real-ESRGAN ncnn-vulkan (binary + models)
$dl = "$cache\imgtools\downloads"; New-Item -ItemType Directory -Force $dl | Out-Null
$zip = "$dl\realesrgan-ncnn-vulkan-20220424-windows.zip"
Invoke-WebRequest -UseBasicParsing https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesrgan-ncnn-vulkan-20220424-windows.zip -OutFile $zip
if ((Get-FileHash $zip -Algorithm SHA256).Hash -ne 'ABC02804E17982A3BE33675E4D471E91EA374E65B70167ABC09E31ACB412802D') { throw 'checksum' }
Expand-Archive $zip -DestinationPath "$dl\realesrgan-x" -Force
New-Item -ItemType Directory -Force "$cache\imgtools\realesrgan-ncnn-vulkan", "$cache\models\realesrgan" | Out-Null
Copy-Item "$dl\realesrgan-x\realesrgan-ncnn-vulkan.exe", "$dl\realesrgan-x\vcomp140*.dll" "$cache\imgtools\realesrgan-ncnn-vulkan\"
Copy-Item "$dl\realesrgan-x\models\*" "$cache\models\realesrgan\"

# 2. venv riêng với rembg + onnxruntime GPU
uv venv --python 3.11 "$cache\imgtools-venv"
$py = "$cache\imgtools-venv\Scripts\python.exe"
uv pip install --python $py "rembg[gpu]==2.0.91" "onnxruntime-gpu[cuda,cudnn]==1.32.0" pillow

# 3. Tải trước trọng số rembg (để xưởng không bao giờ tải giữa lúc dựng)
$env:U2NET_HOME = "$cache\models\rembg"
foreach ($m in 'birefnet-general', 'isnet-general-use') {
  & $py -c "import sys; from rembg import new_session; new_session(sys.argv[1], providers=['CPUExecutionProvider'])" $m
}
Remove-Item Env:U2NET_HOME

# 4. Kiểm tra
.venv\Scripts\healthvideo.exe doctor   # mục imgtools phải OK
```

Không có `uv` thì dùng `py -3.11 -m venv` rồi `python -m pip install ...` với cùng phiên bản.
Có thể trỏ python khác bằng biến `HEALTHVIDEO_IMGTOOLS_PYTHON`.

## Dùng trực tiếp

```powershell
$py = 'E:\Protect Your Health\cache\imgtools-venv\Scripts\python.exe'
$c  = 'E:\Protect Your Health\cache'
& $py tools/imgtools/upscale.py --input in.png --output out.png --min-width 2560 `
    --exe "$c\imgtools\realesrgan-ncnn-vulkan\realesrgan-ncnn-vulkan.exe" --models-dir "$c\models\realesrgan"
& $py tools/imgtools/cutout.py --input in.png --output cut.png --model birefnet-general --models-dir "$c\models\rembg"
& $py tools/imgtools/compare.py upscale --source in.png --variant anime=out.png --region mat:400,300,200,200 --out sheet.png
```

Mỗi script in một dòng JSON cuối cùng (kích thước, thời gian, model, VRAM đỉnh theo `nvidia-smi`).
Trong code xưởng dùng `healthvideo.visuals.postprocess.upscale_illustration` / `cutout_illustration`:
chạy ẩn cửa sổ, có timeout, cache theo sha256 ảnh vào + model + tham số
(`cache/imgtools-cache/`), receipt `<tên>.upscale.json` / `<tên>.cutout.json` cạnh ảnh ra. Lỗi trả
`PostprocessError(code)` với `missing_tool`, `out_of_memory`, `timeout`, `failed`, `invalid_output`;
ảnh gốc không bao giờ bị ghi đè hay xóa.

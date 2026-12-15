import subprocess
import argparse
import sys
import zipfile
from pathlib import Path
import shutil
import json

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from pnakotus.paths import WORK, codec_script, python_exe, tool as _pnak_tool  # noqa: E402

TRACE_A = codec_script("trace_a", "trace_a.py")
PYTHON = python_exe()

FFMPEG = _pnak_tool("ffmpeg", "bin", "ffmpeg.exe")
FFPROBE = _pnak_tool("ffmpeg", "bin", "ffprobe.exe")
REALESRGAN = _pnak_tool("realesrgan", "realesrgan-ncnn-vulkan.exe")
RIFE = _pnak_tool("rife", "rife-ncnn-vulkan.exe")
FLASHVSR_UP = Path(__file__).resolve().parent / "flashvsr_up.py"
sys.path.insert(0, str(FLASHVSR_UP.parent))
import flashvsr_up  # noqa: E402

OUTPUT = WORK / "trace_v"
OUTPUT.mkdir(parents=True, exist_ok=True)

VPNak_PROXY = "proxy.mp4"
VPNak_AUDIO = "audio.ecdc"
VPNak_META = "meta.json"


def run(cmd):
    print("\nRUN:", " ".join(str(c) for c in cmd))
    subprocess.run(cmd, check=True)


def get_fps(video):
    cmd = [
        str(FFPROBE),
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=r_frame_rate",
        "-of", "json",
        str(video),
    ]
    result = subprocess.check_output(cmd)
    data = json.loads(result)
    rate = data["streams"][0]["r_frame_rate"]
    num, den = rate.split("/")
    return float(num) / float(den)


def write_vpnak(vpnak_path: Path, proxy_mp4: Path, audio_ecdc: Path, meta: dict) -> Path:
    vpnak_path = Path(vpnak_path)
    vpnak_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(vpnak_path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.write(proxy_mp4, VPNak_PROXY)
        z.write(audio_ecdc, VPNak_AUDIO)
        z.writestr(VPNak_META, json.dumps(meta, indent=2))
    return vpnak_path


def extract_vpnak(vpnak_path: Path, dest_dir: Path) -> tuple[Path, Path, dict]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(vpnak_path) as z:
        z.extractall(dest_dir)
    proxy = dest_dir / VPNak_PROXY
    audio = dest_dir / VPNak_AUDIO
    meta_path = dest_dir / VPNak_META
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    return proxy, audio, meta


def get_size(video) -> tuple[int, int]:
    out = subprocess.check_output([
        str(FFPROBE), "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height", "-of", "json", str(video),
    ])
    st = json.loads(out)["streams"][0]
    return int(st["width"]), int(st["height"])


def restore_size(proxy_video: Path, input_path: Path) -> tuple[int, int]:
    """Taille de sortie : proxy × facteur de réduction de l'encodage (meta.scale), en pixels pairs."""
    scale = 3.0
    meta_path = OUTPUT / "vpnak_extract" / VPNak_META
    if Path(input_path).suffix.lower() == ".vpnak" and meta_path.exists():
        scale = float(json.loads(meta_path.read_text(encoding="utf-8")).get("scale", 3))
    w, h = get_size(proxy_video)
    return int(round(w * scale / 2)) * 2, int(round(h * scale / 2)) * 2


def resolve_restore_inputs(input_path: Path) -> tuple[Path, Path, str]:
    """Retourne (proxy_mp4, audio_ecdc, base_stem)."""
    input_path = Path(input_path)
    ext = input_path.suffix.lower()

    if ext == ".vpnak":
        tmp = OUTPUT / "vpnak_extract"
        shutil.rmtree(tmp, ignore_errors=True)
        proxy, audio, meta = extract_vpnak(input_path, tmp)
        base = meta.get("stem") or input_path.stem
        return proxy, audio, base

    if ext == ".mp4":
        proxy = input_path
        base = proxy.stem.replace("_TRACE", "")
        audio = proxy.parent / f"{base}.ecdc"
        if not audio.exists():
            alt = OUTPUT / f"{base}.ecdc"
            if alt.exists():
                audio = alt
        return proxy, audio, base

    raise ValueError(
        f"Entrée non reconnue : {input_path.name} "
        "(attendu .vpnak ou legacy *_TRACE.mp4)"
    )


# ---------------------------------------------------
# ENCODE
# ---------------------------------------------------

def encode_trace(input_video, scale=3, audio_bw=1.5, out_dir=None, *, notice_stem=None):
    input_video = Path(input_video)
    stem = notice_stem or input_video.stem

    proxy = OUTPUT / f"{stem}_TRACE.mp4"
    audio_ecdc = OUTPUT / f"{stem}.ecdc"
    vpnak = OUTPUT / f"{stem}.vpnak"

    work = OUTPUT / "encode_work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()

    audio_wav = work / "audio.wav"
    fps = get_fps(input_video)

    print("SOURCE FPS:", fps)

    print("\n--- EXTRACT AUDIO ---")
    run([
        str(FFMPEG), "-y", "-i", str(input_video),
        "-vn", "-ac", "2", "-ar", "48000", str(audio_wav),
    ])

    print("\n--- TRACE-A ENCODE ---")
    run([
        PYTHON, str(TRACE_A), "encode",
        str(audio_wav), str(audio_ecdc), "--bandwidth", str(audio_bw),
    ])

    print("\n--- VIDEO CLAMP + PROXY ---")
    vf = (
        "scale='min(1920,iw)':'min(1920,ih)':force_original_aspect_ratio=decrease,"
        f"scale=iw/{scale}:ih/{scale},"
        f"fps={fps/2}"
    )
    run([
        str(FFMPEG), "-y", "-i", str(input_video),
        "-vf", vf, "-c:v", "libsvtav1", "-crf", "38", "-preset", "6",
        "-an", str(proxy),
    ])

    meta = {"stem": stem, "source_fps": fps, "scale": scale, "audio_bw": audio_bw}
    write_vpnak(vpnak, proxy, audio_ecdc, meta)

    shutil.rmtree(work, ignore_errors=True)

    if out_dir:
        dest_dir = Path(out_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / vpnak.name
        shutil.copy2(vpnak, dest)
        print(f"\nNotice : {dest}")
    else:
        print(f"\nNotice : {vpnak}")

    return vpnak


# ---------------------------------------------------
# RESTORE
# ---------------------------------------------------

def restore_trace(input_path, out_dir=None):
    input_path = Path(input_path)
    proxy_video, audio_ecdc, base = resolve_restore_inputs(input_path)

    if not proxy_video.exists():
        raise FileNotFoundError(f"Proxy vidéo introuvable : {proxy_video}")
    if not audio_ecdc.exists():
        raise FileNotFoundError(f"Notice audio introuvable : {audio_ecdc}")

    work = OUTPUT / "restore_work"
    frames = work / "frames"
    frames_up = work / "frames_up"
    frames_rife = work / "frames_rife"
    audio_wav = work / "audio.wav"

    shutil.rmtree(work, ignore_errors=True)
    frames.mkdir(parents=True)
    frames_up.mkdir()
    frames_rife.mkdir()

    fps_proxy = get_fps(proxy_video)
    final_fps = fps_proxy * 2
    print("PROXY FPS:", fps_proxy)

    print("\n--- EXTRACT PROXY FRAMES ---")
    run([
        str(FFMPEG), "-i", str(proxy_video),
        "-qscale:v", "1", str(frames / "%05d.png"),
    ])

    taille = restore_size(proxy_video, input_path)
    if flashvsr_up.available():
        print(f"\n--- FLASHVSR UPSCALE → {taille[0]}x{taille[1]} ---")
        run([
            PYTHON, str(FLASHVSR_UP), str(frames), str(frames_up),
            "--taille", f"{taille[0]}x{taille[1]}",
        ])
    else:
        print("\n--- ESRGAN UPSCALE (FlashVSR absent : tools/flashvsr) ---")
        run([
            str(REALESRGAN),
            "-i", str(frames), "-o", str(frames_up),
            "-s", "4", "-n", "realesrgan-x4plus", "-t", "512",
        ])

    print("\n--- RIFE INTERPOLATION ---")
    run([
        str(RIFE),
        "-i", str(frames_up), "-o", str(frames_rife), "-m", "rife-v4.6",
    ])

    print("\n--- TRACE-A RESTORE AUDIO ---")
    run([
        PYTHON, str(TRACE_A), "restore", str(audio_ecdc), str(audio_wav),
    ])

    out_dir = Path(out_dir) if out_dir else OUTPUT
    out_dir.mkdir(parents=True, exist_ok=True)
    final = out_dir / f"{base}_restored.mp4"

    print("\n--- FINAL VIDEO BUILD ---")
    run([
        str(FFMPEG),
        "-framerate", str(final_fps),
        "-i", str(frames_rife / "%08d.png"),
        "-i", str(audio_wav),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        "-shortest", str(final),
    ])

    shutil.rmtree(work, ignore_errors=True)
    print(f"\nRestauré : {final}")
    return final


# ---------------------------------------------------
# CLI
# ---------------------------------------------------

def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")

    enc = sub.add_parser("encode")
    enc.add_argument("input")
    enc.add_argument("--audio-bw", type=float, default=1.5,
                     help="Débit audio TRACE-A (MOSS Nano) en kbps, 0.125 à 2.0 (défaut: 1.5)")
    enc.add_argument("--out", default=None, help="Dossier de sortie (.vpnak)")
    enc.add_argument(
        "--notice-stem",
        default=None,
        help="Nom de la notice sans extension (défaut : nom du fichier source)",
    )

    res = sub.add_parser("restore")
    res.add_argument("input", help=".vpnak ou legacy *_TRACE.mp4")
    res.add_argument("--out", default=None, help="Dossier de sortie vidéo restaurée")

    dec = sub.add_parser("decode")
    dec.add_argument("input")
    dec.add_argument("--out", default=None)

    args = parser.parse_args()

    if args.cmd == "encode":
        encode_trace(
            args.input,
            audio_bw=args.audio_bw,
            out_dir=args.out,
            notice_stem=args.notice_stem,
        )
    elif args.cmd in ("restore", "decode"):
        restore_trace(args.input, out_dir=args.out)
    else:
        print("Usage:")
        print("  encode <video> [--out <dir>]")
        print("  decode <fichier.vpnak> [--out <dir>]")


if __name__ == "__main__":
    main()

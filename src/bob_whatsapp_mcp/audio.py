"""Cross-platform Opus/OGG voice conversion helpers with native .ogg passthrough."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from bob_whatsapp_mcp.paths import resolve_system_binary


def ffmpeg_install_hint() -> str:
    if sys.platform == "win32":
        return "Install ffmpeg with `winget install Gyan.FFmpeg` or `scoop install ffmpeg`, or supply an .ogg/.opus file."
    if sys.platform == "darwin":
        return "Install ffmpeg with `brew install ffmpeg`, or supply an .ogg/.opus file."
    return "Install ffmpeg with your package manager (e.g. `sudo apt install ffmpeg`), or supply an .ogg/.opus file."


def convert_to_opus_ogg(
    input_file: str,
    output_file: str | None = None,
    bitrate: str = "32k",
    sample_rate: int = 24000,
) -> str:
    """Convert an audio file to Opus in an Ogg container using ffmpeg."""
    if not os.path.isfile(input_file):
        raise FileNotFoundError(f"Input file not found: {input_file}")

    if output_file is None:
        output_file = os.path.splitext(input_file)[0] + ".ogg"

    output_dir = os.path.dirname(output_file)
    if output_dir and not os.path.exists(output_dir):
        os.makedirs(output_dir, exist_ok=True)

    ffmpeg_bin = resolve_system_binary("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError(f"ffmpeg is required to transcode {Path(input_file).suffix or 'audio'} to Ogg/Opus. {ffmpeg_install_hint()}")

    cmd = [
        ffmpeg_bin,
        "-i",
        input_file,
        "-c:a",
        "libopus",
        "-b:a",
        bitrate,
        "-ar",
        str(sample_rate),
        "-application",
        "voip",
        "-vbr",
        "on",
        "-compression_level",
        "10",
        "-frame_duration",
        "60",
        "-y",
        output_file,
    ]

    try:
        subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=True,
        )
        return output_file
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("ffmpeg timed out while converting audio") from exc
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"Failed to convert audio with ffmpeg: {exc.stderr}") from exc


def convert_to_opus_ogg_temp(
    input_file: str,
    bitrate: str = "32k",
    sample_rate: int = 24000,
) -> str:
    """Convert an audio file to a temporary .ogg/.opus file (or copy directly if already .ogg/.opus without ffmpeg)."""
    if not os.path.isfile(input_file):
        raise FileNotFoundError(f"Input file not found: {input_file}")

    suffix = Path(input_file).suffix.lower()
    temp_file = tempfile.NamedTemporaryFile(suffix=".ogg", delete=False)
    temp_path = temp_file.name
    temp_file.close()

    try:
        if suffix in {".ogg", ".opus"} and resolve_system_binary("ffmpeg") is None:
            shutil.copy2(input_file, temp_path)
            return temp_path
        convert_to_opus_ogg(input_file, temp_path, bitrate, sample_rate)
        return temp_path
    except Exception:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
        raise

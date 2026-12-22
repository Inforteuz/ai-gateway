"""Post-processing for the "pro" video model: motion-interpolated higher frame rate.

Flow renders 24 fps clips. The pro model raises them to VIDEO_PRO_FPS with ffmpeg's
motion-compensated interpolation (minterpolate, mci). It is CPU work (the server once
overheated on a busy browser cluster), so it runs niced, with a bounded number of cores,
one clip at a time, and with a timeout. The filter itself uses one core only (more than a
minute for an 8 s clip, 2026-12-23), so the clip is cut into parts that are done side by side. If ffmpeg is missing or fails, the caller
reports the pro model as unavailable instead of silently delivering a plain clip.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import tempfile

from . import logs
from . import settings as cfg

log = logs.get("video_post")
_ONE_AT_A_TIME = asyncio.Lock()


class PostError(RuntimeError):
    pass


def ffmpeg_path() -> str | None:
    return cfg.FFMPEG_BIN if os.path.isfile(cfg.FFMPEG_BIN or "") else shutil.which("ffmpeg")


ENCODE = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p"]
PAD = 4             # source frames around a part: the filter needs its neighbours to match an uncut run
MIN_PART = 24       # source frames; shorter parts would not pay for their own start-up


def _filter(fps: int) -> str:
    return f"minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1"


def interpolate_args(src: str, dst: str, fps: int, threads: int) -> list[str]:
    return ["-hide_banner", "-loglevel", "error", "-y", "-threads", str(threads), "-i", src,
            "-vf", _filter(fps), *ENCODE, "-c:a", "copy", "-movflags", "+faststart", dst]


def part_args(src: str, dst: str, fps: int, rate: float, first: int, last: int | None) -> list[str]:
    """Source frames first..last (exclusive; None = to the end), interpolated, without sound."""
    cut = f"trim=start_frame={max(0, first - PAD)}" + ("" if last is None else f":end_frame={last + PAD}")
    keep = f"trim=start={max(0.0, first / rate - 0.001):.6f}" + ("" if last is None else f":end={last / rate - 0.001:.6f}")
    return ["-hide_banner", "-loglevel", "error", "-y", "-i", src, "-an",
            "-vf", f"{cut},{_filter(fps)},{keep},setpts=PTS-STARTPTS", *ENCODE, "-threads", "1", dst]


def split(frames: int, cores: int) -> list[tuple[int, int | None]]:
    n = max(1, min(cores, frames // MIN_PART))
    edges = [frames * i // n for i in range(n)]
    return list(zip(edges, [*edges[1:], None]))


async def _run(binary: str, args: list[str]) -> None:
    proc = await asyncio.create_subprocess_exec("nice", "-n", "10", binary, *args,
                                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    try:
        _, err = await proc.communicate()
    finally:
        if proc.returncode is None:         # timed out, or another part failed
            proc.kill()
            await proc.wait()
    if proc.returncode != 0:
        raise PostError(f"ffmpeg exited {proc.returncode}: {(err or b'').decode(errors='replace')[-200:]}")


async def _shape(binary: str, src: str) -> tuple[float, int] | None:
    """(frames per second, number of frames) as ffmpeg reports them; None when it does not say."""
    proc = await asyncio.create_subprocess_exec(binary, "-hide_banner", "-i", src, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    text = (await proc.communicate())[1].decode(errors="replace")
    length = re.search(r"Duration: (\d+):(\d+):([\d.]+)", text)
    rate = re.search(r"Video:.*?([\d.]+) fps", text)
    if not length or not rate or float(rate.group(1)) <= 0:
        return None
    seconds = int(length.group(1)) * 3600 + int(length.group(2)) * 60 + float(length.group(3))
    return float(rate.group(1)), round(seconds * float(rate.group(1)))


async def _in_parts(binary: str, folder: str, src: str, dst: str, fps: int) -> bool:
    shape = await _shape(binary, src)
    parts = split(shape[1], cfg.VIDEO_POST_THREADS) if shape else []
    if len(parts) < 2:
        return False
    names = [f"part{i}.mp4" for i in range(len(parts))]
    async with asyncio.TaskGroup() as group:
        for name, (first, last) in zip(names, parts):
            group.create_task(_run(binary, part_args(src, os.path.join(folder, name), fps, shape[0], first, last)))
    listing = os.path.join(folder, "parts.txt")
    with open(listing, "w") as f:
        f.write("".join(f"file '{name}'\n" for name in names))
    await _run(binary, ["-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", listing, "-i", src,
                        "-map", "0:v", "-map", "1:a?", "-c", "copy", "-movflags", "+faststart", dst])
    return True


async def raise_fps(clip: bytes, fps: int | None = None) -> bytes:
    binary = ffmpeg_path()
    if not binary:
        raise PostError("ffmpeg is not installed")
    fps = fps or cfg.VIDEO_PRO_FPS
    folder = tempfile.mkdtemp(prefix="video-post-", dir=cfg.ATTACHMENT_DIR or None)
    src, dst = os.path.join(folder, "in.mp4"), os.path.join(folder, "out.mp4")
    try:
        with open(src, "wb") as f:
            f.write(clip)
        async with _ONE_AT_A_TIME:
            try:
                async with asyncio.timeout(cfg.VIDEO_POST_TIMEOUT):
                    try:
                        done = await _in_parts(binary, folder, src, dst, fps)
                    except* PostError as e:
                        # The clip is already drawn and paid for: the slow way rather than losing it
                        log.warning("interpolation in parts failed, doing it in one piece: %s", e.exceptions[0])
                        done = False
                    if not done:
                        await _run(binary, interpolate_args(src, dst, fps, cfg.VIDEO_POST_THREADS))
            except TimeoutError:
                raise PostError("interpolation timed out") from None
        if not os.path.isfile(dst):
            raise PostError("ffmpeg produced no file")
        with open(dst, "rb") as f:
            out = f.read()
        if out[4:8] != b"ftyp":
            raise PostError("ffmpeg produced no mp4")
        return out
    finally:
        shutil.rmtree(folder, ignore_errors=True)


async def upscale_image(data: bytes, factor: int = 2) -> bytes:
    """Image Pro: `factor`x larger with Lanczos and a light unsharp mask, as a high-quality JPEG.

    A CPU step of well under a second for a 1024 px image. (A learned upscaler such as
    Real-ESRGAN needs the GPU, which the cluster container does not have.)
    """
    binary = ffmpeg_path()
    if not binary:
        raise PostError("ffmpeg is not installed")
    folder = tempfile.mkdtemp(prefix="image-post-", dir=cfg.ATTACHMENT_DIR or None)
    src, dst = os.path.join(folder, "in.img"), os.path.join(folder, "out.jpg")
    try:
        with open(src, "wb") as f:
            f.write(data)
        vf = f"scale=iw*{factor}:ih*{factor}:flags=lanczos,unsharp=5:5:0.6:5:5:0.0"
        proc = await asyncio.create_subprocess_exec(
            "nice", "-n", "10", binary, "-hide_banner", "-loglevel", "error", "-y", "-threads", "2",
            "-i", src, "-vf", vf, "-q:v", "2", dst,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        try:
            _, err = await asyncio.wait_for(proc.communicate(), timeout=60)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise PostError("upscale timed out")
        if proc.returncode != 0 or not os.path.isfile(dst):
            raise PostError(f"ffmpeg exited {proc.returncode}: {(err or b'').decode(errors='replace')[-200:]}")
        with open(dst, "rb") as f:
            out = f.read()
        if out[:2] != b"\xff\xd8":
            raise PostError("ffmpeg produced no JPEG")
        return out
    finally:
        shutil.rmtree(folder, ignore_errors=True)

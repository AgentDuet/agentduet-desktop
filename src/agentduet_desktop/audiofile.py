"""The format of the recording the owner keeps: AAC in `.m4a` on a Mac, WAV elsewhere.

WHY (Stanley, 2026-10-16). The merge was 24 kHz stereo 16-bit WAV: 5.8 MB a minute, so ten
three-minute calls a day came to about 60 GB a year. AAC at `BITRATE` is about 0.36 MB a minute.
`.m4a` is what an iPhone's own call recording and Voice Memos save, plays in Quick Look,
QuickTime, iPhone and Windows, and Apple's encoder ships with macOS (`afconvert`), so nothing is
bundled and Apple carries the AAC licence. MP3 was the other candidate (the PBX convention, patents
expired) but macOS has no MP3 encoder, so it would mean bundling LAME.

WHAT IS STILL WAV: the legs in `carry.legs()`. They are working files that transcription reads,
so the full app's transcript never comes from compressed audio. Only the owner's copy is
compressed — and AgentDuet AI transcribes that copy, through `read` (the cost: see `BITRATE`).

ELSEWHERE, OR IF THE ENCODER FAILS, the recording stays WAV: a call is never lost to a format.
Older recordings stay WAV too; every reader takes every kind (`EXTENSIONS`).

MP3 IN AGENTDUET TEAM, WHEN LAME IS INSTALLED (2026-10-23). A partner's customers are used to MP3
(Samip). LAME is LGPL, which the open-source procedure does not allow in the app, so the app
contains none of it: it runs a `lame` the OWNER installed (`brew install lame`), as a separate
program, the way it runs `afconvert`. With none found, a team recording is `.m4a` as elsewhere.
"""
from __future__ import annotations

import logging
import os
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import wave

logger = logging.getLogger("secretary")

#: Every extension a kept recording may have, preferred first.
EXTENSIONS = (".m4a", ".mp3", ".wav")

#: MP3 bit rate for the stereo recording: 32 kbps a party, ~0.47 MB a minute. MP3 needs more than
#: AAC (`BITRATE`) for the same speech; never transcribed from (see BITRATE), so it is for people.
MP3_BITRATE = 64_000

#: WHERE A `lame` THE OWNER INSTALLED LIVES. An app opened from Finder runs with a PATH that does
#: not include Homebrew's, so `which` alone would miss it there and find it in a terminal.
LAME_PLACES = ("/opt/homebrew/bin/lame", "/usr/local/bin/lame")

#: AAC bit rate for the stereo recording: 24 kbps a party, ~0.36 MB a minute (16x smaller).
#: MEASURED 2026-10-16 on three real calls (English, Mandarin, Malay), each side transcribed by
#: Qwen3-ASR from the WAV and from AAC decoded back, as word similarity to the WAV's transcript.
#: The WAV run twice gave 1.000, so every difference is the codec:
#:   32k 0.23-0.84 · 48k 0.74-0.84 · 64k 0.30-0.84 · 96k 0.79-0.93
#: No rate is transparent to the speech model, and 64k bought nothing over 48k. So nothing in
#: the full app transcribes this file: it transcribes the WAV legs. AgentDuet AI, which has only
#: this file, is the one reader that pays.
BITRATE = 48_000

#: Long enough for a four-hour call on a slow Mac; `afconvert` does a 4-minute call in ~0.1 s.
TIMEOUT_SECONDS = 300


def _afconvert() -> str | None:
    return shutil.which("afconvert")


def _lame() -> str | None:
    """The owner's own `lame`, or None. Never one of ours: the app ships no MP3 encoder."""
    if found := shutil.which("lame"):
        return found
    return next((p for p in LAME_PLACES if os.access(p, os.X_OK)), None)


def extension() -> str:
    """The extension a NEW recording gets on this machine."""
    from . import edition
    if edition.name() == edition.TEAM and _lame():
        return ".mp3"
    return ".m4a" if _afconvert() else ".wav"


def find(folder: pathlib.Path, stem: str) -> pathlib.Path | None:
    """The kept recording for `stem` in `folder`, whichever format it was saved in."""
    for ext in EXTENSIONS:
        p = folder / f"{stem}{ext}"
        if p.is_file():
            return p
    return None


def is_recording(name: str) -> bool:
    return name.lower().endswith(EXTENSIONS)


def write(out: pathlib.Path, channels: int, rate: int, width: int, frames: bytes) -> pathlib.Path | None:
    """Save PCM as the call's recording at `out` (its suffix is replaced). The path written, or None.

    WRITTEN WHOLE, BY RENAME, like the call's `.txt`: AgentDuet AI may be watching the folder,
    and must never read half a file.
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.suffix == ".mp3" and (lame := _lame()):
        final = out.with_suffix(".mp3")
        part = final.with_name(f".{final.name}.part")
        with tempfile.TemporaryDirectory() as tmp:
            src = pathlib.Path(tmp) / "call.wav"
            _write_wav(src, channels, rate, width, frames)
            try:
                subprocess.run([lame, "--quiet", "-b", str(MP3_BITRATE // 1000), str(src), str(part)],
                               check=True, capture_output=True, timeout=TIMEOUT_SECONDS)
                os.replace(part, final)
                return final
            except (OSError, subprocess.SubprocessError) as exc:
                part.unlink(missing_ok=True)
                # AAC NEXT, then WAV: a call is never lost to a format.
                logger.warning("could not encode %s as MP3 (%s) — trying AAC", final.name, exc)
                out = out.with_suffix(".m4a")
    if out.suffix == ".m4a" and (tool := _afconvert()):
        final = out.with_suffix(".m4a")
        part = final.with_name(f".{final.name}.part")
        with tempfile.TemporaryDirectory() as tmp:
            src = pathlib.Path(tmp) / "call.wav"
            _write_wav(src, channels, rate, width, frames)
            try:
                subprocess.run([tool, "-f", "m4af", "-d", "aac", "-b", str(BITRATE), str(src), str(part)],
                               check=True, capture_output=True, timeout=TIMEOUT_SECONDS)
                os.replace(part, final)
                return final
            except (OSError, subprocess.SubprocessError) as exc:
                part.unlink(missing_ok=True)
                # KEEP THE CALL. A recording in the bigger format beats none.
                logger.warning("could not encode %s as AAC (%s) — keeping it as WAV", final.name, exc)
    final = out.with_suffix(".wav")
    part = final.with_name(f".{final.name}.part")
    try:
        _write_wav(part, channels, rate, width, frames)
        os.replace(part, final)
    except (OSError, wave.Error) as exc:
        part.unlink(missing_ok=True)
        logger.warning("could not write %s (%s)", final.name, exc)
        return None
    return final


def _write_wav(path: pathlib.Path, channels: int, rate: int, width: int, frames: bytes) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(frames)


def _caf_varint(n: int) -> bytes:
    """Encode a non-negative integer as a CoreAudio CAF big-endian 7-bit varint."""
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.reverse()
    return bytes(out)


def _opus_packet_frames(pkt: bytes) -> int:
    """Return the number of 48 kHz PCM frames encoded in one Opus packet (RFC 6716 §3.1)."""
    if not pkt:
        return 0
    toc = pkt[0]
    cfg = (toc >> 3) & 0x1F
    if cfg < 12:
        frame = (480, 960, 1920, 2880)[cfg & 3]
    elif cfg < 16:
        frame = (480, 960)[cfg & 1]
    else:
        frame = (120, 240, 480, 960)[cfg & 3]
    code = toc & 0x03
    if code == 0:
        count = 1
    elif code in (1, 2):
        count = 2
    else:
        if len(pkt) < 2:
            return 0
        count = pkt[1] & 0x3F
    return frame * count


def _ogg_opus_to_caf(data: bytes) -> bytes:
    """Remux an Ogg Opus stream (RFC 7845) into a CoreAudio `.caf` container (Opus).

    WHY: Apple's `afconvert` only added native Ogg (`Oggf`) container support in macOS 15.4+,
    while this app supports down to macOS 14.0 (Sonoma). CoreAudio has natively decoded Opus
    inside `.caf` (`caff`/`opus`) since macOS 10.13, so remuxing the raw Opus packets lets
    `afconvert` decode fallback recordings on every supported macOS release with zero extra
    dependencies.
    """
    packets: list[bytes] = []
    cur = bytearray()
    pos = 0
    granule = 0
    serial: int | None = None
    n = len(data)
    while pos + 27 <= n and data[pos:pos + 4] == b"OggS":
        header_type = data[pos + 5]
        gran = struct.unpack_from("<q", data, pos + 6)[0]
        page_serial = struct.unpack_from("<I", data, pos + 14)[0]
        nsegs = data[pos + 26]
        segs_end = pos + 27 + nsegs
        if segs_end > n:
            raise OSError("truncated Ogg page header")
        lacing = data[pos + 27:segs_end]
        body_end = segs_end + sum(lacing)
        if body_end > n:
            raise OSError("truncated Ogg page body")
        if serial is None:
            serial = page_serial
        if page_serial == serial:
            if gran > 0:
                granule = gran
            body_pos = segs_end
            for seg_len in lacing:
                cur.extend(data[body_pos:body_pos + seg_len])
                body_pos += seg_len
                if seg_len < 255:
                    packets.append(bytes(cur))
                    cur.clear()
            if header_type & 0x04:
                break
        pos = body_end

    if len(packets) < 3 or not packets[0].startswith(b"OpusHead") or len(packets[0]) < 19:
        raise OSError("not an Ogg Opus stream")
    if (packets[0][8] & 0xF0) != 0 or not packets[1].startswith(b"OpusTags"):
        raise OSError("unsupported Ogg Opus header")
    channels = packets[0][9]
    pre_skip = struct.unpack_from("<H", packets[0], 10)[0]
    mapping = packets[0][18]
    audio_pkts = [p for p in packets[2:] if p]
    if not audio_pkts or channels not in (1, 2) or mapping != 0:
        raise OSError("unsupported Ogg Opus channel layout")

    frame_counts = [_opus_packet_frames(p) for p in audio_pkts]
    if any(fc <= 0 for fc in frame_counts):
        raise OSError("invalid Opus packet TOC")
    total_frames = sum(frame_counts)
    constant_fpp = frame_counts[0] if len(set(frame_counts)) == 1 else 0
    if granule > pre_skip:
        valid_frames = max(0, min(total_frames - pre_skip, granule - pre_skip))
    else:
        valid_frames = max(0, total_frames - pre_skip)
    rem_frames = max(0, total_frames - pre_skip - valid_frames)

    def _chunk(ctype: bytes, body: bytes) -> bytes:
        return ctype + struct.pack(">q", len(body)) + body

    desc = struct.pack(">d4sIIIII", 48000.0, b"opus", 0, 0, constant_fpp, channels, 0)
    pakt_entries = bytearray()
    for pkt, fc in zip(audio_pkts, frame_counts):
        pakt_entries.extend(_caf_varint(len(pkt)))
        if constant_fpp == 0:
            pakt_entries.extend(_caf_varint(fc))
    pakt = struct.pack(">qqII", len(audio_pkts), valid_frames, pre_skip, rem_frames) + bytes(pakt_entries)
    audio_data = struct.pack(">I", 0) + b"".join(audio_pkts)
    return b"caff\x00\x01\x00\x00" + _chunk(b"desc", desc) + _chunk(b"pakt", pakt) + _chunk(b"data", audio_data)


def _windows_decoder() -> str | None:
    """Path to the bundled Windows Recorder executable (which supports `--decode` for Ogg Opus)."""
    if sys.platform != "win32":
        return None
    from . import shell
    exe = shell._recorder_window()
    return str(exe) if exe.is_file() else None


def read(path: pathlib.Path) -> tuple[int, int, int, bytes]:
    """(channels, rate, sample width, PCM frames) of a kept recording. Raises OSError."""
    suffix = path.suffix.lower()
    if suffix in (".m4a", ".mp3", ".ogg", ".opus"):
        tool = _afconvert()
        if tool:
            with tempfile.TemporaryDirectory() as tmp:
                src = path
                if suffix in (".ogg", ".opus"):
                    try:
                        caf = pathlib.Path(tmp) / "call.caf"
                        caf.write_bytes(_ogg_opus_to_caf(path.read_bytes()))
                        src = caf
                    except OSError:
                        # Non-Opus Ogg (e.g. Vorbis): let afconvert try directly on macOS 15.4+.
                        src = path
                pcm = pathlib.Path(tmp) / "call.wav"
                try:
                    subprocess.run([tool, "-f", "WAVE", "-d", "LEI16", str(src), str(pcm)],
                                   check=True, capture_output=True, timeout=TIMEOUT_SECONDS)
                except subprocess.SubprocessError as exc:
                    raise OSError(f"{path.name}: could not decode ({exc})") from exc
                return _read_wav(pcm)
        if suffix in (".ogg", ".opus") and (win_dec := _windows_decoder()):
            with tempfile.TemporaryDirectory() as tmp:
                pcm = pathlib.Path(tmp) / "call.wav"
                try:
                    subprocess.run([win_dec, "--decode", str(path), str(pcm)],
                                   check=True, capture_output=True, timeout=TIMEOUT_SECONDS)
                except subprocess.SubprocessError as exc:
                    raise OSError(f"{path.name}: could not decode ({exc})") from exc
                return _read_wav(pcm)
        raise OSError(f"{path.name}: no decoder on this machine")
    return _read_wav(path)


def read_bytes(data: bytes, suffix: str = ".ogg") -> tuple[int, int, int, bytes]:
    """Decode raw audio bytes (e.g. Ogg Opus fallback recording) into PCM frames. Raises OSError."""
    if not data:
        raise OSError("empty audio payload")
    ext = suffix if suffix.startswith(".") else f".{suffix}"
    with tempfile.TemporaryDirectory() as tmp:
        src = pathlib.Path(tmp) / f"call{ext}"
        src.write_bytes(data)
        return read(src)


def _read_wav(path: pathlib.Path) -> tuple[int, int, int, bytes]:
    try:
        with wave.open(str(path), "rb") as r:
            return r.getnchannels(), r.getframerate(), r.getsampwidth(), r.readframes(r.getnframes())
    except (EOFError, wave.Error) as exc:
        raise OSError(f"{path.name}: {exc}") from exc


#: Lengths already read, by (path, size, mtime). The hub asks for every call of the open person on
#: each poll, and reading an `.m4a`'s length starts a process.
_LENGTHS: dict[tuple, float | None] = {}


def seconds(path: pathlib.Path) -> float | None:
    """How long a kept recording plays, or None when it cannot be read."""
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_size, st.st_mtime_ns)
    if key not in _LENGTHS:
        if len(_LENGTHS) > 4096:
            _LENGTHS.clear()
        _LENGTHS[key] = _seconds(path)
    return _LENGTHS[key]


def _seconds(path: pathlib.Path) -> float | None:
    if path.suffix.lower() in (".m4a", ".mp3"):
        tool = shutil.which("afinfo")
        if not tool:
            return None
        try:
            out = subprocess.run([tool, str(path)], capture_output=True, text=True,
                                 timeout=30, check=True).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        m = re.search(r"estimated duration:\s*([\d.]+)", out)
        return float(m.group(1)) if m else None
    try:
        with wave.open(str(path), "rb") as w:
            return w.getnframes() / float(w.getframerate() or 1)
    except (OSError, EOFError, wave.Error):
        return None

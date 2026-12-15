"""Decode the Harman room-sensor application payload (see README §3).

Layout of every data-frame payload:
    04 02 | PAN dst | PAN src | nwk-seq | type | body ... | sum8
sum8 = sum of the bytes from `type` up to the checksum, & 0xFF.
The date fields are a hypothesis based on a single observed date.
"""

from __future__ import annotations


def clock(b0: int, b1: int, b2: int) -> str:
    """Time of day: minute = b0 & 0x3f, hour = b1 & 0x1f, second = (b2 >> 4) << 2 | b0 >> 6."""
    return f"{b1 & 0x1f:02d}:{b0 & 0x3f:02d}:{((b2 >> 4) << 2) | (b0 >> 6):02d}"


def date(day_byte: int, b2: int, year_byte: int) -> dict:
    """Hypothesis: day = byte >> 3, month = b2 & 0x0f, year = 2000 + (byte & 0x7f)."""
    return {"day": day_byte >> 3, "month": b2 & 0x0F, "year": 2000 + (year_byte & 0x7F),
            "year_flag": bool(year_byte & 0x80), "low_bits": day_byte & 0x07}


def decode_payload(payload: bytes) -> dict | None:
    """Decode a MAC payload. None if it is not a Harman application frame."""
    b = bytes(payload)
    if len(b) < 13 or b[0] != 0x04 or b[1] != 0x02:
        return None
    out = {
        "dst": f"0x{b[5]:02x}{b[4]:02x}",
        "src": f"0x{b[9]:02x}{b[8]:02x}",
        "pan": f"0x{b[3]:02x}{b[2]:02x}",
        "nwk_seq": b[10],
        "type": b[11],
        "sum_ok": (sum(b[11:-1]) & 0xFF) == b[-1],
    }
    if b[11] == 0x03 and len(b) >= 25:      # sensor report
        c = (b[12] | b[13] << 8) / 100.0
        out.update(kind="sensor_report", temp_c=round(c, 2), temp_f=round(c * 9 / 5 + 32, 2),
                   unknown_b16=b[16], clock=clock(b[18], b[19], b[20]),
                   clock_set=b[17] != 0x09, date=date(b[17], b[20], b[21]),
                   sum_ok=(sum(b[11:24]) & 0xFF) == b[24])
    elif b[11] == 0x08 and len(b) >= 18:    # stove clock broadcast
        out.update(kind="stove_broadcast", clock=clock(b[13], b[14], b[15]),
                   date=date(b[12], b[15], b[16]))
    else:
        out["kind"] = f"type_{b[11]:02x}"
    return out

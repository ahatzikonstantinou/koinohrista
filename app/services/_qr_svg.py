"""Pure-Python ISO/IEC 18004 byte-mode QR renderer for TOTP and EPC transfers."""

from __future__ import annotations

from html import escape

_FORMAT_LEVEL = {"L": 0b01, "M": 0b00}
# (group 1 block count, data words per block, group 2 count, group 2 data words, ECC words per block)
_BLOCK_SPECS: dict[str, tuple[tuple[int, int, int, int, int], ...]] = {
    "L": (
        (1, 19, 0, 0, 7), (1, 34, 0, 0, 10), (1, 55, 0, 0, 15),
        (1, 80, 0, 0, 20), (1, 108, 0, 0, 26), (2, 68, 0, 0, 18),
        (2, 78, 0, 0, 20), (2, 97, 0, 0, 24), (2, 116, 0, 0, 30),
        (2, 68, 2, 69, 18), (4, 81, 0, 0, 20), (2, 92, 2, 93, 24),
    ),
    "M": (
        (1, 16, 0, 0, 10), (1, 28, 0, 0, 16), (1, 44, 0, 0, 26),
        (2, 32, 0, 0, 18), (2, 43, 0, 0, 24), (4, 27, 0, 0, 16),
        (4, 31, 0, 0, 18), (2, 38, 2, 39, 22), (3, 36, 2, 37, 22),
        (4, 43, 1, 44, 26), (1, 50, 4, 51, 30), (6, 36, 2, 37, 22),
        (8, 37, 1, 38, 22),
    ),
}
_ALIGNMENT_CENTERS = (
    (), (6, 18), (6, 22), (6, 26), (6, 30), (6, 34), (6, 22, 38),
    (6, 24, 42), (6, 26, 46), (6, 28, 50), (6, 30, 54), (6, 32, 58), (6, 34, 62),
)
_MASK_FNS = (
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: ((r // 2) + (c // 3)) % 2 == 0,
    lambda r, c: ((r * c) % 2) + ((r * c) % 3) == 0,
    lambda r, c: (((r * c) % 2) + ((r * c) % 3)) % 2 == 0,
    lambda r, c: (((r + c) % 2) + ((r * c) % 3)) % 2 == 0,
)
_N3_A, _N3_B = [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0], [0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1]


def _gf_mul(x: int, y: int) -> int:
    z = 0
    for i in range(7, -1, -1):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        if (y >> i) & 1:
            z ^= x
    return z


def _rs_remainder(data: list[int], degree: int) -> list[int]:
    gen = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            gen[j] = _gf_mul(gen[j], root) ^ (gen[j + 1] if j + 1 < degree else 0)
        root = _gf_mul(root, 2)
    res = [0] * degree
    for byte in data:
        factor = byte ^ res[0]
        res = res[1:] + [0]
        for i, coeff in enumerate(gen):
            res[i] ^= _gf_mul(coeff, factor)
    return res


def _select_version_and_encode(payload: bytes, ecc: str) -> tuple[int, list[int]]:
    n = len(payload)
    specs = _BLOCK_SPECS[ecc]
    for ver, (g1_n, g1_d, g2_n, g2_d, ec_len) in enumerate(specs, start=1):
        total_data = g1_n * g1_d + g2_n * g2_d
        cc_bits = 8 if ver < 10 else 16
        if 4 + cc_bits + n * 8 > total_data * 8:
            continue
        bits = [0, 1, 0, 0]  # Byte mode
        bits.extend((n >> s) & 1 for s in range(cc_bits - 1, -1, -1))
        bits.extend((b >> s) & 1 for b in payload for s in range(7, -1, -1))
        bits.extend([0] * min(4, total_data * 8 - len(bits)))
        bits.extend([0] * ((-len(bits)) % 8))
        data_cw = [sum(bits[i + b] << (7 - b) for b in range(8)) for i in range(0, len(bits), 8)]
        for idx in range(total_data - len(data_cw)):
            data_cw.append(0xEC if idx % 2 == 0 else 0x11)
        blocks, eccs, pos = [], [], 0
        for count, d_len in ((g1_n, g1_d), (g2_n, g2_d)):
            for _ in range(count):
                blk = data_cw[pos : pos + d_len]
                pos += d_len
                blocks.append(blk)
                eccs.append(_rs_remainder(blk, ec_len))
        out = [blk[i] for i in range(max(g1_d, g2_d)) for blk in blocks if i < len(blk)]
        out.extend(ec[i] for i in range(ec_len) for ec in eccs)
        return ver, out
    raise ValueError(f"QR payload exceeds maximum supported capacity (V{len(specs)} ECC-{ecc}).")


def _build_function_grid(version: int) -> tuple[list[list[int]], list[list[bool]]]:
    size = version * 4 + 17
    grid = [[0] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def set_fn(r: int, c: int, val: int) -> None:
        if 0 <= r < size and 0 <= c < size:
            grid[r][c], func[r][c] = val, True

    for r0, c0 in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                dist = max(abs(dr - 3), abs(dc - 3))
                set_fn(r0 + dr, c0 + dc, 1 if dist in (0, 1, 3) else 0)
    for cr in _ALIGNMENT_CENTERS[version - 1]:
        for cc in _ALIGNMENT_CENTERS[version - 1]:
            if not func[cr][cc]:
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        set_fn(cr + dr, cc + dc, 1 if max(abs(dr), abs(dc)) != 1 else 0)
    for i in range(8, size - 8):
        if not func[6][i]:
            set_fn(6, i, 1 - (i % 2))
        if not func[i][6]:
            set_fn(i, 6, 1 - (i % 2))
    set_fn(size - 8, 8, 1)
    for i in range(9):
        if i != 6:
            func[8][i] = func[i][8] = True
    for i in range(8):
        func[8][size - 1 - i] = True
        if i < 7:
            func[size - 1 - i][8] = True
    if version >= 7:
        rem = version
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        v_bits = (version << 12) | rem
        for i in range(18):
            r, c, bit = i // 3, size - 11 + (i % 3), (v_bits >> i) & 1
            set_fn(r, c, bit)
            set_fn(c, r, bit)
    return grid, func


def _place_codewords(grid: list[list[int]], func: list[list[bool]], codewords: list[int]) -> None:
    size = len(grid)
    stream = [(cw >> s) & 1 for cw in codewords for s in range(7, -1, -1)]
    idx, upward, col = 0, True, size - 1
    while col > 0:
        if col == 6:
            col -= 1
        for row in (range(size - 1, -1, -1) if upward else range(size)):
            for c in (col, col - 1):
                if not func[row][c] and idx < len(stream):
                    grid[row][c] = stream[idx]
                    idx += 1
        upward = not upward
        col -= 2


def _apply_format_and_mask(
    base: list[list[int]], func: list[list[bool]], mask: int, ecc: str,
) -> list[list[int]]:
    size, pred = len(base), _MASK_FNS[mask]
    grid = [
        [base[r][c] ^ (1 if (not func[r][c] and pred(r, c)) else 0) for c in range(size)]
        for r in range(size)
    ]
    fmt_data = (_FORMAT_LEVEL[ecc] << 3) | mask
    rem = fmt_data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    fmt_bits = ((fmt_data << 10) | rem) ^ 0x5412
    top_left = (
        (0, 8), (1, 8), (2, 8), (3, 8), (4, 8), (5, 8), (7, 8), (8, 8),
        (8, 7), (8, 5), (8, 4), (8, 3), (8, 2), (8, 1), (8, 0),
    )
    for i, (row, col) in enumerate(top_left):
        bit = (fmt_bits >> i) & 1
        grid[row][col] = bit
        if i < 8:
            grid[8][size - 1 - i] = bit
        else:
            grid[size - 15 + i][8] = bit
    return grid


def _penalty_score(grid: list[list[int]]) -> int:
    size, score = len(grid), 0
    for is_col in (False, True):
        for i in range(size):
            line = [grid[j][i] if is_col else grid[i][j] for j in range(size)]
            run, prev = 0, -1
            for val in line:
                if val == prev:
                    run += 1
                else:
                    if run >= 5:
                        score += run - 2
                    prev, run = val, 1
            if run >= 5:
                score += run - 2
            score += sum(40 for k in range(size - 10) if line[k : k + 11] in (_N3_A, _N3_B))
    score += sum(
        3 for r in range(size - 1) for c in range(size - 1)
        if grid[r][c] == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]
    )
    dark = sum(sum(row) for row in grid)
    return score + int(abs(dark * 100 / (size * size) - 50) // 5) * 10


def build_qr_matrix(data: str, *, ecc: str = "L") -> list[list[int]]:
    """Encode a UTF-8 string into an ISO/IEC 18004 QR Code module matrix."""
    if not isinstance(data, str) or not data:
        raise ValueError("QR data must be a non-empty string.")
    if ecc not in _BLOCK_SPECS:
        raise ValueError("Unsupported QR error correction level.")
    version, codewords = _select_version_and_encode(data.encode("utf-8"), ecc)
    base_grid, func = _build_function_grid(version)
    _place_codewords(base_grid, func, codewords)
    candidates = (_apply_format_and_mask(base_grid, func, mask, ecc) for mask in range(8))
    return min(candidates, key=_penalty_score)


def render_qr_svg(
    data: str, *, quiet_zone: int = 4, title: str = "2FA QR Code", ecc: str = "L",
) -> str:
    """Render ``data`` as a crisp standalone inline ``<svg>`` QR code (zero external deps)."""
    if quiet_zone < 0:
        raise ValueError("quiet_zone must be non-negative.")
    matrix = build_qr_matrix(data, ecc=ecc)
    size = len(matrix)
    total = size + 2 * quiet_zone
    paths: list[str] = []
    for r, row in enumerate(matrix):
        c = 0
        while c < size:
            if row[c]:
                start = c
                while c < size and row[c]:
                    c += 1
                paths.append(f"M{start + quiet_zone},{r + quiet_zone}h{c - start}v1h-{c - start}z")
            else:
                c += 1
    safe_label = escape(title or "2FA QR Code", quote=True)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'role="img" aria-label="{safe_label}" shape-rendering="crispEdges">'
        f'<rect width="100%" height="100%" fill="#ffffff"/>'
        f'<path d="{"".join(paths)}" fill="#000000"/>'
        f"</svg>"
    )

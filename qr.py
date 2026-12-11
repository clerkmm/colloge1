"""Small QR code generator (byte mode, error correction M, versions 1-14) that returns a PNG."""
import io

from PIL import Image

ECC_PER_BLOCK = [None, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24]
NUM_BLOCKS = [None, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9]


def _mul(x, y):
    z = 0
    for i in range(7, -1, -1):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _divisor(degree):
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _mul(root, 2)
    return result


def _remainder(data, divisor):
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _mul(coef, factor)
    return result


def _raw_modules(ver):
    r = (16 * ver + 128) * ver + 64
    if ver >= 2:
        n = ver // 7 + 2
        r -= (25 * n - 10) * n - 55
        if ver >= 7:
            r -= 36
    return r


def _data_codewords(ver):
    return _raw_modules(ver) // 8 - ECC_PER_BLOCK[ver] * NUM_BLOCKS[ver]


def _bit(x, i):
    return (x >> i) & 1


def _align_positions(ver):
    if ver == 1:
        return []
    n = ver // 7 + 2
    size = ver * 4 + 17
    step = (ver * 4 + n * 2 + 1) // (n * 2 - 2) * 2
    return sorted([size - 7 - i * step for i in range(n - 1)] + [6])


def _codewords(text):
    data = text.encode("utf-8")
    for ver in range(1, 15):
        cc = 8 if ver <= 9 else 16
        if 4 + cc + len(data) * 8 <= _data_codewords(ver) * 8:
            break
    else:
        raise ValueError("text too long for QR")
    bits = []

    def add(val, n):
        bits.extend((val >> i) & 1 for i in range(n - 1, -1, -1))
    cap = _data_codewords(ver) * 8
    add(4, 4)
    add(len(data), cc)
    for b in data:
        add(b, 8)
    add(0, min(4, cap - len(bits)))
    add(0, -len(bits) % 8)
    pad = 0xEC
    while len(bits) < cap:
        add(pad, 8)
        pad ^= 0xEC ^ 0x11
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    nb, ecc_len = NUM_BLOCKS[ver], ECC_PER_BLOCK[ver]
    raw = _raw_modules(ver) // 8
    short = nb - raw % nb
    short_len = raw // nb
    div = _divisor(ecc_len)
    blocks, k = [], 0
    for i in range(nb):
        dat = words[k:k + short_len - ecc_len + (0 if i < short else 1)]
        k += len(dat)
        ecc = _remainder(dat, div)
        if i < short:
            dat = dat + [0]
        blocks.append(dat + ecc)
    out = []
    for i in range(len(blocks[0])):
        for j, blk in enumerate(blocks):
            if i != short_len - ecc_len or j >= short:
                out.append(blk[i])
    return ver, out


def _penalty(m, size):
    p = 0
    for grid in (m, [list(c) for c in zip(*m)]):
        for row in grid:
            run = 1
            for i in range(1, size):
                if row[i] == row[i - 1]:
                    run += 1
                else:
                    p += run - 2 if run >= 5 else 0
                    run = 1
            p += run - 2 if run >= 5 else 0
            s = "".join("1" if v else "0" for v in row)
            p += 40 * (s.count("10111010000") + s.count("00001011101"))
    for y in range(size - 1):
        for x in range(size - 1):
            if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                p += 3
    dark = sum(map(sum, m))
    return p + int(abs(dark * 100 / (size * size) - 50) // 5) * 10


def matrix(text):
    ver, data = _codewords(text)
    size = ver * 4 + 17
    m = [[False] * size for _ in range(size)]
    fn = [[False] * size for _ in range(size)]

    def setf(x, y, v):
        m[y][x] = bool(v)
        fn[y][x] = True

    def format_bits(mask):
        d = mask  # error correction level M has format bits 0
        rem = d
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = ((d << 10) | rem) ^ 0x5412
        for i in range(6):
            setf(8, i, _bit(bits, i))
        setf(8, 7, _bit(bits, 6))
        setf(8, 8, _bit(bits, 7))
        setf(7, 8, _bit(bits, 8))
        for i in range(9, 15):
            setf(14 - i, 8, _bit(bits, i))
        for i in range(8):
            setf(size - 1 - i, 8, _bit(bits, i))
        for i in range(8, 15):
            setf(8, size - 15 + i, _bit(bits, i))
        setf(8, size - 8, True)

    for i in range(size):
        setf(6, i, i % 2 == 0)
        setf(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < size and 0 <= y < size:
                    setf(x, y, max(abs(dx), abs(dy)) not in (2, 4))
    pos = _align_positions(ver)
    for i, cy in enumerate(pos):
        for j, cx in enumerate(pos):
            if (i == 0 and j == 0) or (i == 0 and j == len(pos) - 1) or (i == len(pos) - 1 and j == 0):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    setf(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)
    format_bits(0)
    if ver >= 7:
        rem = ver
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        bits = (ver << 12) | rem
        for i in range(18):
            a, b = size - 11 + i % 3, i // 3
            setf(a, b, _bit(bits, i))
            setf(b, a, _bit(bits, i))
    i = 0
    for right in range(size - 1, 0, -2):
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                y = size - 1 - vert if ((right + 1) & 2) == 0 else vert
                if not fn[y][x] and i < len(data) * 8:
                    m[y][x] = bool(_bit(data[i >> 3], 7 - (i & 7)))
                    i += 1
    masks = [lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
             lambda x, y: (x + y) % 3 == 0, lambda x, y: (x // 3 + y // 2) % 2 == 0,
             lambda x, y: x * y % 2 + x * y % 3 == 0, lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
             lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0]

    def apply(k):
        for y in range(size):
            for x in range(size):
                if not fn[y][x] and masks[k](x, y):
                    m[y][x] = not m[y][x]
    best, best_p = 0, None
    for k in range(8):
        apply(k)
        format_bits(k)
        p = _penalty(m, size)
        apply(k)
        if best_p is None or p < best_p:
            best, best_p = k, p
    apply(best)
    format_bits(best)
    return m


def png(text, scale=12, border=4):
    m = matrix(text)
    n = len(m) + border * 2
    img = Image.new("1", (n, n), 1)
    px = img.load()
    for y, row in enumerate(m):
        for x, v in enumerate(row):
            if v:
                px[x + border, y + border] = 0
    img = img.resize((n * scale, n * scale), Image.NEAREST).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()

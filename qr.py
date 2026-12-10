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

def _data_cap(ver):
    return _raw_modules(ver) // 8 - ECC_PER_BLOCK[ver] * NUM_BLOCKS[ver]

def _align_positions(ver):
    if ver == 1:
        return []
    n = ver // 7 + 2
    step = 26 if ver == 32 else ((ver * 4 + n * 2 + 1) // (n * 2 - 2)) * 2
    pos = [6]
    cur = ver * 4 + 10
    for _ in range(n - 1):
        pos.insert(1, cur)
        cur -= step
    return pos

def _encode(text):
    raw = text.encode("utf-8")
    ver = next((v for v in range(1, 15) if _data_cap(v) >= len(raw) + (2 if v < 10 else 3)), None)
    if ver is None:
        raise ValueError("Payload too long for QR")

    bits = []
    def put(val, length):
        for i in range(length - 1, -1, -1):
            bits.append((val >> i) & 1)

    put(0b0100, 4)
    put(len(raw), 8 if ver < 10 else 16)
    for b in raw:
        put(b, 8)
    cap_bits = _data_cap(ver) * 8
    put(0, min(4, cap_bits - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    codewords = [sum(bits[i + j] << (7 - j) for j in range(8)) for i in range(0, len(bits), 8)]
    pad = [0xEC, 0x11]
    while len(codewords) < _data_cap(ver):
        codewords.append(pad[len(codewords) % 2])

    nb = NUM_BLOCKS[ver]
    eb = ECC_PER_BLOCK[ver]
    total_cw = _raw_modules(ver) // 8
    short_len = total_cw // nb
    long_blocks = total_cw % nb
    short_data = short_len - eb
    div = _divisor(eb)
    blocks, eccs, idx = [], [], 0
    for b in range(nb):
        dlen = short_data + (1 if b >= nb - long_blocks else 0)
        blk = codewords[idx:idx + dlen]
        idx += dlen
        blocks.append(blk)
        eccs.append(_remainder(blk, div))

    stream = []
    for i in range(short_data + 1):
        for blk in blocks:
            if i < len(blk):
                stream.append(blk[i])
    for i in range(eb):
        for ecc in eccs:
            stream.append(ecc[i])

    size = ver * 4 + 17
    mod = [[0] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def set_func(x, y, v):
        if 0 <= x < size and 0 <= y < size:
            mod[y][x] = 1 if v else 0
            func[y][x] = True

    def finder(cx, cy):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                dist = max(abs(dx), abs(dy))
                set_func(cx + dx, cy + dy, dist != 2 and dist != 4)

    finder(3, 3)
    finder(size - 4, 3)
    finder(3, size - 4)

    ap = _align_positions(ver)
    for ay in ap:
        for ax in ap:
            if (ax == 6 and ay == 6) or (ax == 6 and ay == size - 7) or (ax == size - 7 and ay == 6):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    set_func(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)

    for i in range(8, size - 8):
        set_func(i, 6, i % 2 == 0)
        set_func(6, i, i % 2 == 0)

    for i in range(9):
        if i != 6:
            func[8][i] = func[i][8] = True
    for i in range(8):
        func[8][size - 1 - i] = func[size - 1 - i][8] = True
    set_func(8, size - 8, 1)

    if ver >= 7:
        rem = ver
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        vbits = (ver << 12) | rem
        for i in range(18):
            bit = (vbits >> i) & 1
            a, b = size - 11 + (i % 3), i // 3
            set_func(a, b, bit)
            set_func(b, a, bit)

    bit_stream = [(cw >> (7 - j)) & 1 for cw in stream for j in range(8)]
    bi, upward = 0, True
    for right in range(size - 1, 0, -2):
        if right == 6:
            right = 5
        ys = range(size - 1, -1, -1) if upward else range(size)
        for y in ys:
            for dx in (0, -1):
                x = right + dx
                if not func[y][x] and bi < len(bit_stream):
                    mod[y][x] = bit_stream[bi]
                    bi += 1
        upward = not upward

    masks = [
        lambda x, y: (x + y) % 2 == 0,
        lambda x, y: y % 2 == 0,
        lambda x, y: x % 3 == 0,
        lambda x, y: (x + y) % 3 == 0,
        lambda x, y: (y // 2 + x // 3) % 2 == 0,
        lambda x, y: (x * y) % 2 + (x * y) % 3 == 0,
        lambda x, y: ((x * y) % 2 + (x * y) % 3) % 2 == 0,
        lambda x, y: ((x + y) % 2 + (x * y) % 3) % 2 == 0,
    ]

    best_score, best_grid = 10**9, None
    for m_idx, m_fn in enumerate(masks):
        g = [row[:] for row in mod]
        for y in range(size):
            for x in range(size):
                if not func[y][x] and m_fn(x, y):
                    g[y][x] ^= 1
        fmt_data = (0b00 << 3) | m_idx
        rem = fmt_data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        fbits = ((fmt_data << 10) | rem) ^ 0x5412
        for i in range(15):
            b = (fbits >> i) & 1
            if i < 6:
                g[8][i] = b
            elif i < 8:
                g[8][i + 1] = b
            else:
                g[14 - i][8] = b
            if i < 8:
                g[size - 1 - i][8] = b
            elif i < 9:
                g[8][size - 8] = b
            else:
                g[8][size - 15 + i] = b
        score = sum(
            1 for y in range(size - 1) for x in range(size - 1)
            if g[y][x] == g[y][x + 1] == g[y + 1][x] == g[y + 1][x + 1]
        ) * 3
        if score < best_score:
            best_score, best_grid = score, g

    return best_grid

def png(text, scale=8, border=4):
    grid = _encode(text)
    n = len(grid)
    dim = (n + border * 2) * scale
    img = Image.new("RGB", (dim, dim), "white")
    px = img.load()
    for y in range(n):
        for x in range(n):
            if grid[y][x]:
                x0, y0 = (x + border) * scale, (y + border) * scale
                for dy in range(scale):
                    for dx in range(scale):
                        px[x0 + dx, y0 + dy] = (0, 0, 0)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()

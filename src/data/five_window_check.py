"""Five (pentagon) window / barricade / zombie-path checker. Read-only: it never writes game files.

Usage:  python3 five_window_check.py <blackops .dz | pentagon_statics.group.bin | built BOZ Redux mod folder or .zip>

For every navmesh window link (the one-way climb a zombie takes over a barricade) it checks:
  1. a barricade entity with the link's id exists, sits within 30 cm of the link and faces along it, and the
     link's polygon has flag 128 (the flag that makes zombies stop and tear the boards down);
  2. both ends of the link land on walkable navmesh (outside zone -> inside floor);
  3. the climb opening (100-180 cm above the floor) is free of physics collision;
and for every PT_ZombieSpawn: the spawn's navmesh zone reaches at least one window's outside end.
A zombie that fails any of these stands outside (or in) the window for good.

Formats (found on v5.32 Five): navmesh = Detour tiles ('VAND' v7), polys 40 bytes (type byte at +37, 0x40 =
off-mesh link poly), off-mesh links 40 bytes (6f pos in m, radius, 0.9, u16 poly, u8 flags, u8 side, u32 entity id),
plus an 8-byte trailer per tile. Collision = Bullet 'BULLETf_v278' file, ARAY chunks of int32 indices and
float4 vertices in cm. Entity transforms are in cm.
"""
import os, sys, struct, math, collections
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'lib'))
import dz, nav

def djb2(s):
    h = 5381
    for c in s.lower().encode(): h = (h * 33 + c) & 0xffffffff
    return h
H = djb2
RES, ENTSPEC, NAVMESH, COMPSPEC = H('resgroupresources'), H('cisentityspec'), H('cisnavmesh'), H('ciscomponentspec')
BARRICADE, NAME, POS, ROT = H('cbarricade'), H('name'), H('m_localposition'), H('m_localrotation')

def lists(d):  # ResGroup resource lists: {class hash: [(offset, size)]}
    p = d.find(struct.pack('<I', RES)); q = p + 12; n = struct.unpack_from('<I', d, p + 8)[0]; out = {}
    for _ in range(n):
        ch, cnt = struct.unpack_from('<II', d, q); q += 9; items = []
        for _ in range(cnt):
            s = struct.unpack_from('<I', d, q + 1)[0]; items.append((q, s)); q += s
        q += 1; out[ch] = items
    return out

def entity(d, q, s):
    body = d[q + 5:q + s]; ent = dict(hash=struct.unpack_from('<I', body, 0)[0], comps=set(), props={})
    o = 8
    while o < len(body) - 15 and struct.unpack_from('<I', body, o)[0] == COMPSPEC:
        cls, sz = struct.unpack_from('<II', body, o + 8); ent['comps'].add(cls); end = o + 16 + sz; r = o + 32
        while r < end - 23:
            _, _, one, pr, one2, vs = struct.unpack_from('<6I', body, r)
            if one != 1 or one2 != 1: break
            ent['props'].setdefault(pr, body[r + 24:r + 24 + vs]); r += 24 + vs
        o = end
    nm = ent['props'].get(NAME)
    ent['name'] = nm.split(b'\0')[0].decode('latin1') if nm else None
    ent['pos'] = struct.unpack('<3f', ent['props'][POS][:12]) if POS in ent['props'] else None
    ent['rot'] = struct.unpack('<4f', ent['props'][ROT][:16]) if ROT in ent['props'] else None
    return ent

def offmesh_links(nb, T):
    out = []
    for t in T:
        for i in range(t['omc']):
            o = t['oo'] + 40 * i; pos = struct.unpack_from('<6f', nb, o); poly, _, _, uid = struct.unpack_from('<HBBI', nb, o + 32)
            pflags = struct.unpack_from('<I', nb, t['po'] + 40 * poly + 28)[0] if poly < t['pc'] else 0
            out.append(dict(a=np.array(pos[:3]) * 100, b=np.array(pos[3:]) * 100, uid=uid, pflags=pflags))
    return out

def nav_polys(nb, T):
    P = []
    for ti, t in enumerate(T):
        for i in range(t['pc']):
            o = t['po'] + 40 * i; vc = min(nb[o + 36], 6); vs = struct.unpack_from('<6H', nb, o + 4)[:vc]
            ne = struct.unpack_from('<6H', nb, o + 16)[:vc]
            P.append(dict(t=ti, i=i, V=t['verts'][list(vs)].astype(float) * 100, ne=ne, link=bool(nb[o + 37] & 0xc0)))
    return P

def zones(P):
    idx = {(p['t'], p['i']): k for k, p in enumerate(P)}; par = list(range(len(P)))
    def f(x):
        while par[x] != x: par[x] = par[par[x]]; x = par[x]
        return x
    grid = collections.defaultdict(list); E = []
    for k, p in enumerate(P):
        n = len(p['V'])
        for e, nv in enumerate(p['ne']):
            if nv & 0x8000:
                a, b = p['V'][e], p['V'][(e + 1) % n]; E.append((k, a, b))
                for v in (a, b, (a + b) / 2): grid[(int(v[0] // 50), int(v[2] // 50))].append(len(E) - 1)
            elif nv and (p['t'], nv - 1) in idx: par[f(k)] = f(idx[(p['t'], nv - 1)])
    for k, a, b in E:  # tile-border portals: join collinear overlapping edges of different tiles
        d = b - a; ln = math.hypot(d[0], d[2])
        if ln < 1: continue
        cand = set()
        for v in (a, b, (a + b) / 2):
            gx, gz = int(v[0] // 50), int(v[2] // 50)
            for dx in (-1, 0, 1):
                for dzz in (-1, 0, 1): cand.update(grid.get((gx + dx, gz + dzz), []))
        for j in cand:
            k2, a2, b2 = E[j]
            if P[k2]['t'] == P[k]['t'] or f(k) == f(k2): continue
            off = lambda v: abs((v[0] - a[0]) * d[2] - (v[2] - a[2]) * d[0]) / ln
            if off(a2) > 3 or off(b2) > 3 or abs((a2[1] + b2[1]) / 2 - (a[1] + b[1]) / 2) > 60: continue
            t1 = ((a2[0] - a[0]) * d[0] + (a2[2] - a[2]) * d[2]) / ln / ln; t2 = ((b2[0] - a[0]) * d[0] + (b2[2] - a[2]) * d[2]) / ln / ln
            if max(t1, t2) < 0.01 or min(t1, t2) > 0.99: continue
            par[f(k)] = f(k2)
    return [f(k) for k in range(len(P))]

def locate(P, pt, maxdy=150):
    best = None
    for k, p in enumerate(P):
        if p['link']: continue
        V = p['V']; x, z = pt[0], pt[2]; inside = False; n = len(V)
        for i in range(n):
            a, b = V[i], V[(i + 1) % n]
            if (a[2] > z) != (b[2] > z) and x < (b[0] - a[0]) * (z - a[2]) / (b[2] - a[2] + 1e-9) + a[0]: inside = not inside
        if inside:
            dy = abs(V[:, 1].mean() - pt[1])
            if dy < maxdy and (best is None or dy < best[1]): best = (k, dy)
    return best[0] if best else None

def collision(d):
    s = d.find(b'BULLETf_'); p = s + 12; idx = vtx = None
    while p < len(d):
        code = d[p:p + 4]; ln, _, _, nr = struct.unpack_from('<iIii', d, p + 4)
        if code == b'DNA1' or not code.isalnum() or ln < 0: break
        if code == b'ARAY' and nr > 100:
            if ln == 4 * nr and nr % 3 == 0 and idx is None: idx = np.frombuffer(d, np.int32, nr, p + 20).reshape(-1, 3)
            elif ln == 16 * nr and vtx is None: vtx = np.frombuffer(d, np.float32, 4 * nr, p + 20).reshape(-1, 4)[:, :3].astype(float)
        p += 20 + ln
    assert idx is not None and vtx is not None and idx.max() < len(vtx), 'collision mesh not understood'
    A, B, C = vtx[idx[:, 0]], vtx[idx[:, 1]], vtx[idx[:, 2]]
    return A, B, C, np.minimum(np.minimum(A, B), C), np.maximum(np.maximum(A, B), C)

def seg_hit(col, p, q):
    A, B, C, LO, HI = col; lo = np.minimum(p, q) - 1; hi = np.maximum(p, q) + 1
    m = np.nonzero(np.all((HI >= lo) & (LO <= hi), axis=1))[0]
    if not len(m): return False
    a, e1, e2 = A[m], B[m] - A[m], C[m] - A[m]; dv = q - p; h = np.cross(dv, e2); det = np.einsum('ij,ij->i', e1, h)
    ok = np.abs(det) > 1e-9; f = np.where(ok, 1 / np.where(ok, det, 1), 0); s = p - a
    u = f * np.einsum('ij,ij->i', s, h); qv = np.cross(s, e1); v = f * (qv @ dv); t = f * np.einsum('ij,ij->i', e2, qv)
    return bool(np.any(ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t >= 0) & (t <= 1)))

def load(path):
    if os.path.isdir(path) or path.lower().endswith('.zip'):   # a built BOZ Redux mod (folder or .zip)
        import zipfile, fnmatch
        if os.path.isdir(path):
            names = [os.path.join(r, f) for r, _, fs in os.walk(path) for f in fs]; read = lambda n: open(n, 'rb').read()
        else:
            z = zipfile.ZipFile(path); names = z.namelist(); read = z.read
        hits = sorted(n for n in names if fnmatch.fnmatch(os.path.basename(n), '*_statics.group.bin'))
        assert hits, 'no *_statics.group.bin in ' + path
        pick = [n for n in hits if 'pentagon' in n] or hits
        print('checking', pick[0], '\n'); return read(pick[0])
    if open(path, 'rb').read(4) == b'DTRZ':
        D, files, chunks, _, _ = dz.parse(path)
        i = [k for k, f in enumerate(files) if f[0] == 'pentagon_statics.group.bin'][0]
        return b''.join(bytes(D[chunks[c][0]:chunks[c][0] + chunks[c][1]]) for c in files[i][2])
    return open(path, 'rb').read()

def main(path):
    d = load(path); L = lists(d); problems = []
    ents = [entity(d, q, s) for q, s in L[ENTSPEC]]
    bars = {e['hash']: e for e in ents if BARRICADE in e['comps']}
    q, s = L[NAVMESH][0]; nb = d[q + 5:q + s]; T = nav.tiles(nb); links = offmesh_links(nb, T)
    P = nav_polys(nb, T); Z = zones(P); size = collections.Counter(Z); col = collision(d)
    print(f'{len(bars)} barricades, {len(links)} navmesh links, {len(P)} navmesh polys in {len(size)} zones, {len(col[0])} collision tris\n')
    outside = {}
    for m in links:
        b = bars.get(m['uid']); a, bb = m['a'], m['b']; dv = bb - a; flat = math.hypot(dv[0], dv[2])
        za, zb = locate(P, a), locate(P, bb)
        if b is None:
            print(f'link {m["uid"]:#010x}: no barricade (elevator-shaft / drop link), {np.linalg.norm(dv):.0f} cm'); continue
        nm = b['name'].replace('_Barricade_Plank', ''); bad = []
        mid = (a + bb) / 2; dist = np.linalg.norm(np.array(b['pos']) - mid)
        if dist > 30: bad.append(f'barricade {dist:.0f} cm from its link')
        if not m['pflags'] & 128: bad.append(f'link polygon flags {m["pflags"]:#x} lack 128 (zombies do not stop to tear the boards)')
        yaw = math.degrees(2 * math.atan2(b['rot'][1], b['rot'][3])); lyaw = math.degrees(math.atan2(dv[0], dv[2]))
        dyaw = abs((yaw - lyaw + 180) % 360 - 180)
        if dyaw > 20: bad.append(f'barricade turned {dyaw:.0f} deg from the climb direction')
        if za is None: bad.append('outside end not on navmesh')
        if zb is None: bad.append('inside end not on navmesh')
        if za is not None and size[Z[za]] < 3: bad.append(f'outside end on a {size[Z[za]]}-poly island')
        if zb is not None and size[Z[zb]] < 20: bad.append(f'inside end on a {size[Z[zb]]}-poly island')
        n = np.array([dv[0], 0, dv[2]]) / flat; side = np.array([n[2], 0, -n[0]])
        blocked = [h for h in (100, 120, 140, 160, 180) if sum(seg_hit(col, a + [0, h, 0] + side * l, bb + [0, h, 0] + side * l) for l in (-25, 0, 25)) >= 2]
        if len(blocked) >= 2: bad.append(f'collision across the window opening at {blocked} cm')
        if za is not None: outside.setdefault(Z[za], []).append(nm)
        problems += [f'{nm}: {x}' for x in bad]
        print(f'{nm:13s} {"OK" if not bad else "PROBLEM: " + "; ".join(bad)}')
    linked = {m['uid'] for m in links}
    for b in bars.values():
        if b['hash'] not in linked and b['pos'] and locate(P, b['pos'], 200) is not None:
            problems.append(f'{b["name"]}: barricade in the play area with no navmesh window link')
    print()
    for e in ents:
        if e['name'] and 'ZombieSpawn' in e['name'] and e['name'].startswith('PT_'):
            z = locate(P, e['pos'], 200); w = outside.get(Z[z], []) if z is not None else []
            if z is None: problems.append(f'{e["name"]}: not on navmesh')
            elif not w and size[Z[z]] < 100: problems.append(f'{e["name"]}: its zone reaches no window')
            print(f'{e["name"]:17s} -> {", ".join(w) if w else ("main floor" if z is not None and size[Z[z]] >= 100 else "NOTHING")}')
    print('\nRESULT:', 'no problems found' if not problems else f'{len(problems)} problem(s)')
    for p in problems: print('  -', p)
    return 1 if problems else 0

if __name__ == '__main__':
    sys.exit(main(sys.argv[1]))

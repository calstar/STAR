import json, math, sys, io, os, urllib.request
sys.path.insert(0, '/home/user/STAR/star-openrocket')
import numpy as np
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patheffects as pe
from matplotlib.lines import Line2D
from PIL import Image
from physics.dispersion import stats as S

BASE = '/home/user/STAR/star-openrocket/tools/lost-rocket/runs/2026-05-03'
RUN = BASE + ('/' + sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] else '')
LEAN = sys.argv[2] if len(sys.argv) > 2 else 'leaning with or into the wind'
import os
FRAME = [BASE + '/' + d for d in os.environ['MAP_FRAME'].split(',')] if os.environ.get('MAP_FRAME') else [RUN] if 'final' in RUN else ([BASE + '/rail-downwind', BASE + '/rail-into-wind'] if len(sys.argv) > 1 else [RUN])
r = json.load(open(RUN + '/result.json'))
lat0, lon0 = r['site']['lat'], r['site']['lon']
smp = r['samples']; st = r['stats']
la, lo, sc = np.array(smp['lat']), np.array(smp['lon']), np.array(smp['scenario'])

def ll(poly):
    p = np.asarray(poly); a, b = S.to_latlon(p[:, 0], p[:, 1], lat0, lon0); return b, a

# extent: 95 % region + pad, padded
c95 = [c for d in FRAME for l in json.load(open(d + '/result.json'))['stats']['hdr']['levels'] if l['p'] == 0.95 for c in l['contours']]
xs = np.concatenate([ll(c)[0] for c in c95] + [[lon0]]); ys = np.concatenate([ll(c)[1] for c in c95] + [[lat0]])
pad_lon, pad_lat = 0.15 * np.ptp(xs) + 0.01, 0.12 * np.ptp(ys) + 0.01
W, E, Sb, N = xs.min() - pad_lon, xs.max() + pad_lon, ys.min() - pad_lat, ys.max() + pad_lat

# Esri World Imagery tiles, zoom 14
Z = 14
def tile_xy(lat, lon):
    n = 2 ** Z; x = (lon + 180) / 360 * n
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return x, y
def tile_ll(x, y):
    n = 2 ** Z; lon = x / n * 360 - 180
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n)))); return lat, lon
x0, y0 = tile_xy(N, W); x1, y1 = tile_xy(Sb, E)
tx0, ty0, tx1, ty1 = int(x0), int(y0), int(x1), int(y1)
mosaic = Image.new('RGB', ((tx1 - tx0 + 1) * 256, (ty1 - ty0 + 1) * 256))
for tx in range(tx0, tx1 + 1):
    for ty in range(ty0, ty1 + 1):
        f = '/tmp/claude-0/s/433577474348/scratchpad/tiles/%d_%d_%d.jpg' % (Z, ty, tx)
        if not os.path.exists(f):
            req = urllib.request.Request("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/%d/%d/%d" % (Z, ty, tx),
                                         headers={"User-Agent": "star-openrocket-dispersion/1"})
            open(f, 'wb').write(urllib.request.urlopen(req, timeout=60).read())
        mosaic.paste(Image.open(f).convert('RGB'), ((tx - tx0) * 256, (ty - ty0) * 256))
nlat, wlon = tile_ll(tx0, ty0); slat, elon = tile_ll(tx1 + 1, ty1 + 1)

fig, ax = plt.subplots(figsize=(10, 11), dpi=200)
img = np.asarray(mosaic).astype(float) / 255
img = 0.25 + 0.6 * img        # soften the imagery so the marks lead
ax.imshow(img, extent=[wlon, elon, slat, nlat], interpolation='bilinear', zorder=0)

names = [s['name'] for s in st['scenarios']]
COL = ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac']
for i in reversed(range(len(names))):
    m = sc == i
    ax.scatter(lo[m], la[m], s=9, c=COL[i], edgecolors='#1a1a1a', linewidths=0.35, alpha=0.85, zorder=2)

halo = [pe.Stroke(linewidth=4.2, foreground='#111111', alpha=0.8), pe.Normal()]
STY = {0.5: ('-', 2.2), 0.8: ('--', 1.8), 0.95: (':', 2.0)}
for l in st['hdr']['levels']:
    ls, lw = STY[l['p']]
    for k, c in enumerate(l['contours']):
        x, y = ll(c)
        ax.plot(x, y, ls, color='white', lw=lw, path_effects=halo, zorder=4)
    big = max(l['contours'], key=lambda c: len(c)); x, y = ll(big)
    top = l['p'] == 0.5
    j = int(np.argmax(y)) if top else int(np.argmax(x))
    ax.text(x[j], y[j], ('%d %%  (%.0f km²)\n' if top else '  %d %%  (%.0f km²)') % (round(l['p'] * 100), l['area_m2'] / 1e6),
            color='white', fontsize=9.5, fontweight='bold', va='bottom' if top else 'center', ha='center' if top else 'left', path_effects=[pe.withStroke(linewidth=3, foreground='#111111')], zorder=6)

ax.plot(lon0, lat0, marker='^', ms=13, color='white', mec='#111111', mew=1.5, zorder=7)
ax.annotate('Pad (FAR)', (lon0, lat0), xytext=(10, -14), textcoords='offset points', color='white', fontsize=10, fontweight='bold',
            path_effects=[pe.withStroke(linewidth=3, foreground='#111111')], zorder=7)
nm = sc == 0
mla, mlo = float(np.median(la[nm])), float(np.median(lo[nm]))
ax.plot(mlo, mla, marker='X', ms=14, color='#ec4647', mec='white', mew=1.6, zorder=8)
ax.annotate('Most likely\n%.4f, %.4f' % (mla, mlo), (mlo, mla), xytext=(-12, 6), textcoords='offset points', color='white', ha='right',
            fontsize=10, fontweight='bold', path_effects=[pe.withStroke(linewidth=3, foreground='#111111')], zorder=8)

# scale bar 2 km + north arrow
kmdeg = 1000 / (S.radii(lat0)[1] * math.cos(math.radians(lat0))) * 180 / math.pi
bx, by = W + 0.05 * (E - W), Sb + 0.04 * (N - Sb)
ax.plot([bx, bx + 2 * kmdeg], [by, by], color='white', lw=4, solid_capstyle='butt', path_effects=halo, zorder=9)
ax.text(bx + kmdeg, by + 0.012 * (N - Sb), '2 km', color='white', ha='center', fontsize=10, fontweight='bold',
        path_effects=[pe.withStroke(linewidth=3, foreground='#111111')], zorder=9)
nx, ny = E - 0.06 * (E - W), N - 0.10 * (N - Sb)
ax.annotate('N', xy=(nx, ny + 0.06 * (N - Sb)), xytext=(nx, ny), ha='center', color='white', fontsize=13, fontweight='bold',
            arrowprops=dict(arrowstyle='-|>', color='white', lw=2), path_effects=[pe.withStroke(linewidth=3, foreground='#111111')], zorder=9)

ax.set_xlim(W, E); ax.set_ylim(Sb, N); ax.set_aspect(1 / math.cos(math.radians(lat0)))
ax.set_xlabel('Longitude'); ax.set_ylabel('Latitude')
ax.tick_params(labelsize=8, colors='#444444'); [s.set_color('#999999') for s in ax.spines.values()]

handles = [Line2D([], [], ls='', marker='o', ms=6, mfc=COL[i], mec='#1a1a1a', label='%s  (%d)' % (names[i], int((sc == i).sum()))) for i in range(len(names))]
handles += [Line2D([], [], color='#333333', ls=STY[p][0], lw=STY[p][1], label='%d %% most-likely area' % round(p * 100)) for p in (0.5, 0.8, 0.95)]
handles += [Line2D([], [], ls='', marker='X', ms=9, mfc='#ec4647', mec='#333333', label='Most likely (median, both open)'),
            Line2D([], [], ls='', marker='^', ms=9, mfc='white', mec='#333333', label='Pad')]
ax.legend(handles=handles, loc='upper left', fontsize=8.5, framealpha=0.92, title='2000 simulated landings', title_fontsize=9)
fig.suptitle(('Where the rocket landed: rail into the wind (confirmed)' if 'final' in RUN else 'Where the rocket landed: rail ' + LEAN) + ', 3 May 2026', x=0.06, ha='left', fontsize=14, fontweight='bold', y=0.975)
SUB = os.environ.get('MAP_SUB')
ax.set_title((SUB + '\n' if SUB else '12:58 PDT. 60 in + 48 in Iris Ultra at apogee (48 in keeps 30-100 % of its drag in the 60 in wake),\n' if 'final' in RUN else '60 in + 48 in Iris Ultra at apogee, ') + '18,000 ft ±15 %, ' + os.environ.get('MAP_MASS', '40') + ' lb ±10 %, rail 5° ' + LEAN + ', HRRR winds.\n'
             'Simulated (Monte Carlo); search the solid line first, then dashed, then dotted.', loc='left', fontsize=9, color='#444444')
fig.text(0.99, 0.008, 'Imagery: Esri, Maxar, Earthstar Geographics', ha='right', fontsize=7, color='#666666')
fig.tight_layout()
out = RUN + '/dispersion_map.png'
fig.savefig(out, dpi=200); print(out)

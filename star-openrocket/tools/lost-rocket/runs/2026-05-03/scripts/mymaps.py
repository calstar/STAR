"""A Google My Maps import for one run: the three search areas as filled
polygons, the most likely point and the pad -- 5 features, well inside My Maps'
2,000-per-layer import limit (the full dispersion.kml has ~3,200).
The 2,000 landings go in a separate CSV (lat/lon columns), a second layer.
usage: python3 mymaps.py <run dir>
"""
import csv, json, statistics, sys
sys.path.insert(0, '/home/user/STAR/star-openrocket')
from physics.dispersion.stats import to_latlon

RUN = sys.argv[1]
r = json.load(open(RUN + '/result.json'))
site = r['site']
pts = list(csv.DictReader(open(RUN + '/landing_points.csv')))
both = [p for p in pts if p['scenario'].startswith('both')]
mlat = statistics.median(float(p['lat']) for p in both)
mlon = statistics.median(float(p['lon']) for p in both)
# fill AABBGGRR: 50 % red, 80 % orange, 95 % yellow
STY = {0.5: ('ff2b2bd6', '662b2bd6', 'Search first'), 0.8: ('ff1a8cf2', '441a8cf2', 'Search second'),
       0.95: ('ff19d6f2', '2219d6f2', 'Search last')}
out = ['<?xml version="1.0" encoding="UTF-8"?>', '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>',
       '<name>Lost rocket 3 May 2026 - search areas</name>']
for p, (line, fill, _) in STY.items():
    out.append(f'<Style id="a{int(p*100)}"><LineStyle><color>{line}</color><width>3</width></LineStyle>'
               f'<PolyStyle><color>{fill}</color></PolyStyle></Style>')
for lv in sorted(r['stats']['hdr']['levels'], key=lambda l: -l['p']):
    line, fill, what = STY[lv['p']]
    for k, c in enumerate(lv['contours']):
        lat, lon = to_latlon([q[0] for q in c], [q[1] for q in c], site['lat'], site['lon'])
        ring = list(zip(lon, lat)); ring.append(ring[0])
        coords = ' '.join(f'{x:.7f},{y:.7f},0' for x, y in ring)
        nm = f"{int(lv['p']*100)} % area" + (f' (part {k+1})' if len(lv['contours']) > 1 else '')
        out.append(f'<Placemark><name>{nm}</name><description>{what}. Holds {int(lv["p"]*100)} % of the simulated '
                   f'landings; {lv["area_m2"]/1e6:.1f} km2.</description><styleUrl>#a{int(lv["p"]*100)}</styleUrl>'
                   f'<Polygon><outerBoundaryIs><LinearRing><coordinates>{coords}</coordinates></LinearRing>'
                   f'</outerBoundaryIs></Polygon></Placemark>')
out.append(f'<Placemark><name>Most likely spot</name><description>Median landing with both canopies open: '
           f'{mlat:.5f}, {mlon:.5f}</description><Point><coordinates>{mlon:.7f},{mlat:.7f},0</coordinates></Point></Placemark>')
out.append(f'<Placemark><name>Pad (FAR)</name><description>{site["name"]}</description>'
           f'<Point><coordinates>{site["lon"]:.7f},{site["lat"]:.7f},0</coordinates></Point></Placemark>')
out.append('</Document></kml>')
open(RUN + '/google-my-maps.kml', 'w').write('\n'.join(out) + '\n')
with open(RUN + '/google-my-maps-landings.csv', 'w', newline='') as f:
    w = csv.writer(f); w.writerow(['Latitude', 'Longitude', 'Case'])
    for p in pts: w.writerow([p['lat'], p['lon'], p['scenario']])
print(mlat, mlon, len(pts))

"""A printable map of a dispersion: the landings over satellite imagery.

    from physics.dispersion.mapfig import render
    png = render(result)          # result: to_json()'s dict, or a saved result.json

Points coloured by scenario, the 50/80/95 % highest-density contours (solid,
dashed, dotted; white on a dark halo), the most likely spot (median of the
nominal scenario), the pad, a scale bar, a north arrow and a legend with each
scenario's count. Axes are km east/north of the pad -- the same frame as the
imagery (physics/data/far_imagery, bundled; no network) and the app's map.

Needs matplotlib and Pillow (both come with rocketpy, which the server image
installs); imported lazily so the rest of physics.dispersion does not.
"""

from __future__ import annotations

import io
import math

import numpy as np

from physics.dispersion import imagery as IM
from physics.dispersion.export import as_dict, most_likely, nominal_index

#: Scenario colours, chosen to read on desert imagery; dark outline on every point.
COLOURS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#9b59b6"]
#: p -> (line style, width).
LEVEL_STYLE = {0.5: ("-", 2.2), 0.8: ("--", 1.8), 0.95: (":", 2.0)}
HALO = "#111111"


def view(d, margin=0.15):
    """(xmin, xmax, ymin, ymax) m: the widest density contour, the pad and the
    most likely spot, padded by `margin` of the span (at least 500 m)."""
    xs, ys = [0.0], [0.0]
    lv = sorted(d["stats"].get("hdr", {}).get("levels", []), key=lambda l: -l["p"])
    if lv and any(lv[0]["contours"]):
        for c in lv[0]["contours"]:
            p = np.asarray(c, float)
            if p.size:
                xs += list(p[:, 0])
                ys += list(p[:, 1])
    else:
        x = np.asarray(d["samples"]["x"], float)
        y = np.asarray(d["samples"]["y"], float)
        if x.size:
            xs += list(np.percentile(x, [1, 99]))
            ys += list(np.percentile(y, [1, 99]))
    ml = most_likely(d)
    if ml:
        xs.append(ml[2])
        ys.append(ml[3])
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    span = max(x1 - x0, y1 - y0, 1000.0)
    m = max(margin * span, 500.0)
    return x0 - m, x1 + m, y0 - m, y1 + m


def nice(x):
    """Largest 1, 2 or 5 x 10^k not above x."""
    e = 10.0 ** math.floor(math.log10(x))
    for k in (5, 2, 1):
        if k * e <= x:
            return k * e
    return e


def render(r, dpi=150, title=None, imagery=True):
    """PNG bytes. `r` is a DispersionResult or its to_json() dict (every sample:
    the median and the counts are taken from what is passed)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.patheffects as pe
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D

    d = as_dict(r)
    smp, st = d["samples"], d["stats"]
    x = np.asarray(smp["x"], float) / 1e3
    y = np.asarray(smp["y"], float) / 1e3
    sc = np.asarray(smp["scenario"], int)
    names = [s["name"] for s in st.get("scenarios", [])] or ["samples"]
    km = lambda v: v / 1e3  # noqa: E731
    W, E, S, N = view(d)
    # Square up the view so the figure's aspect stays fixed. Metres here
    # (the imagery's frame); the axes are km.
    cx, cy, h = 0.5 * (W + E), 0.5 * (S + N), 0.5 * max(E - W, N - S)
    W, E, S, N = cx - h, cx + h, cy - h, cy + h
    halo = [pe.Stroke(linewidth=4.2, foreground=HALO, alpha=0.85), pe.Normal()]
    txt = [pe.withStroke(linewidth=3, foreground=HALO)]

    fig, ax = plt.subplots(figsize=(9, 9.6), dpi=dpi)
    ax.set_facecolor("#3a3a3a")
    layer = IM.layer_for(W, E, S, N) if imagery else None
    W, E, S, N = km(W), km(E), km(S), km(N)
    if layer is not None:
        img = IM.load(layer).astype(float) / 255.0
        img = 0.12 + 0.78 * img                    # soften so the marks lead
        ax.imshow(img, extent=[km(layer["x0"]), km(layer["x1"]), km(layer["y0"]), km(layer["y1"])],
                  origin="upper", interpolation="bilinear", zorder=0)

    for i in reversed(range(len(names))):
        m = sc == i
        if m.any():
            ax.scatter(x[m], y[m], s=9, c=COLOURS[i % len(COLOURS)], edgecolors="#1a1a1a",
                       linewidths=0.35, alpha=0.85, zorder=2)

    levels = st.get("hdr", {}).get("levels", [])
    for lv in levels:
        ls, lw = LEVEL_STYLE.get(lv["p"], ("-", 1.5))
        cs = [np.asarray(c, float) / 1e3 for c in lv["contours"] if len(c) >= 2]
        for c in cs:
            ax.plot(c[:, 0], c[:, 1], ls, color="white", lw=lw, path_effects=halo, zorder=4)
        if cs:
            big = max(cs, key=len)
            top = lv["p"] == min(l["p"] for l in levels)
            j = int(np.argmax(big[:, 1])) if top else int(np.argmax(big[:, 0]))
            km2 = lv["area_m2"] / 1e6
            area = "%.0f" % km2 if km2 >= 10 else "%.2g" % km2
            ax.text(big[j, 0], big[j, 1],
                    ("%d %%  (%s km²)\n" if top else "  %d %%  (%s km²)")
                    % (round(100 * lv["p"]), area),
                    color="white", fontsize=9, fontweight="bold",
                    va="bottom" if top else "center", ha="center" if top else "left",
                    path_effects=txt, zorder=6, clip_on=True)

    ax.plot(0, 0, marker="^", ms=12, color="white", mec=HALO, mew=1.5, zorder=7)
    ax.annotate("Pad", (0, 0), xytext=(9, -13), textcoords="offset points", color="white",
                fontsize=10, fontweight="bold", path_effects=txt, zorder=7)
    ml = most_likely(d)
    if ml:
        ax.plot(km(ml[2]), km(ml[3]), marker="X", ms=13, color="#ec4647", mec="white",
                mew=1.5, zorder=8)
        ax.annotate("Most likely\n%.5f, %.5f" % (ml[0], ml[1]), (km(ml[2]), km(ml[3])),
                    xytext=(-12, 6), textcoords="offset points", color="white", ha="right",
                    fontsize=9.5, fontweight="bold", path_effects=txt, zorder=8)

    # Scale bar (about a fifth of the width) and north arrow.
    span = E - W
    bar = nice(span / 5.0)
    bx, by = W + 0.05 * span, S + 0.05 * span
    ax.plot([bx, bx + bar], [by, by], color="white", lw=4, solid_capstyle="butt",
            path_effects=halo, zorder=9)
    ax.text(bx + bar / 2, by + 0.015 * span,
            ("%g km" % bar) if bar >= 1 else ("%g m" % round(bar * 1e3)),
            color="white", ha="center", fontsize=10, fontweight="bold", path_effects=txt, zorder=9)
    nx, ny = E - 0.06 * span, N - 0.13 * span
    ax.annotate("N", xy=(nx, ny + 0.07 * span), xytext=(nx, ny), ha="center", va="top",
                color="white", fontsize=13, fontweight="bold",
                arrowprops=dict(arrowstyle="-|>", color="white", lw=2),
                path_effects=txt, zorder=9)
    if layer is not None:
        ax.text(0.99, 0.01, IM.ATTRIBUTION, transform=ax.transAxes, ha="right", va="bottom",
                fontsize=7.5, color="white", path_effects=[pe.withStroke(linewidth=2, foreground=HALO)],
                zorder=10)

    ax.set_xlim(W, E)
    ax.set_ylim(S, N)
    ax.set_aspect("equal")
    ax.set_xlabel("km east of the pad")
    ax.set_ylabel("km north of the pad")
    ax.tick_params(labelsize=8, colors="#444444")

    counts = [int(s.get("n", int((sc == i).sum()))) for i, s in enumerate(st.get("scenarios", []))]
    if not counts:
        counts = [int(sc.size)]
    nom = nominal_index(d)
    handles = [Line2D([], [], ls="", marker="o", ms=6, mfc=COLOURS[i % len(COLOURS)], mec="#1a1a1a",
                      label="%s  (%d)" % (names[i], counts[i])) for i in range(len(names))]
    handles += [Line2D([], [], color="#333333", ls=LEVEL_STYLE.get(lv["p"], ("-", 1.5))[0],
                       lw=LEVEL_STYLE.get(lv["p"], ("-", 1.5))[1],
                       label="%d %% highest-density area" % round(100 * lv["p"]))
                for lv in levels]
    handles += [Line2D([], [], ls="", marker="X", ms=9, mfc="#ec4647", mec="#333333",
                       label="Most likely (median, %s)" % (names[nom] if nom < len(names) else "all")),
                Line2D([], [], ls="", marker="^", ms=9, mfc="white", mec="#333333", label="Pad")]
    ax.legend(handles=handles, loc="upper left", fontsize=8.5, framealpha=0.92,
              title="%d simulated landings" % int(d.get("n_ok", sc.size)), title_fontsize=9)
    import textwrap
    fig.suptitle(textwrap.shorten(title or d.get("name") or "Landing dispersion", 70),
                 x=0.07, ha="left", fontsize=13, fontweight="bold", y=0.975)
    ax.set_title("Monte Carlo landing dispersion, %s. Search the solid line first, then "
                 "dashed, then dotted." % d["site"].get("name", "pad"),
                 loc="left", fontsize=8.5, color="#444444")
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=dpi)
    plt.close(fig)
    return buf.getvalue()

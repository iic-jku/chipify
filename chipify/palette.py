# Copyright (c) 2026 Santiago Hofwimmer
"""
palette.py – Colours for grouped plots, shared by the figures and the TeX export.

Headless on purpose: ``export_latex`` must give a group the colour the figure
gave it without importing matplotlib, so the palettes are hard-coded here and
``plot_manager`` reads them too, rather than each module keeping its own.
Values are matplotlib's: ``cm.tab10`` at its ten colours, ``cm.viridis``
sampled at 11 stops, ``cm.RdYlGn`` (the corner yield matrix) and
``cm.coolwarm`` (the correlation heatmap) at 33 stops each, and ``cm.Pastel1``
(the fail breakdown) at its nine colours. Interpolated, the 33-stop maps stay
within 0.017 of matplotlib's 256-entry tables.
"""
from __future__ import annotations

RGB = tuple[float, float, float]

TAB10: list[RGB] = [
    (0.121569, 0.466667, 0.705882),
    (1.000000, 0.498039, 0.054902),
    (0.172549, 0.627451, 0.172549),
    (0.839216, 0.152941, 0.156863),
    (0.580392, 0.403922, 0.741176),
    (0.549020, 0.337255, 0.294118),
    (0.890196, 0.466667, 0.760784),
    (0.498039, 0.498039, 0.498039),
    (0.737255, 0.741176, 0.133333),
    (0.090196, 0.745098, 0.811765),
]

VIRIDIS_STOPS: list[RGB] = [
    (0.267004, 0.004874, 0.329415),  # 0.0
    (0.282327, 0.094955, 0.417331),  # 0.1
    (0.253935, 0.265254, 0.529983),  # 0.2
    (0.206756, 0.371758, 0.553117),  # 0.3
    (0.163625, 0.471133, 0.558148),  # 0.4
    (0.127568, 0.566949, 0.550556),  # 0.5
    (0.134692, 0.658636, 0.517649),  # 0.6
    (0.266941, 0.748751, 0.440573),  # 0.7
    (0.477504, 0.821444, 0.318195),  # 0.8
    (0.741388, 0.873449, 0.149561),  # 0.9
    (0.993248, 0.906157, 0.143936),  # 1.0
]


def viridis(t: float) -> RGB:
    """Linearly interpolated viridis sample, t in [0, 1]."""
    t = max(0.0, min(1.0, float(t)))
    pos = t * (len(VIRIDIS_STOPS) - 1)
    i = int(pos)
    if i >= len(VIRIDIS_STOPS) - 1:
        return VIRIDIS_STOPS[-1]
    frac = pos - i
    r0, g0, b0 = VIRIDIS_STOPS[i]
    r1, g1, b1 = VIRIDIS_STOPS[i + 1]
    return (r0 + frac * (r1 - r0),
            g0 + frac * (g1 - g0),
            b0 + frac * (b1 - b0))


def category_color(i: int, n: int) -> RGB:
    """Colour of category *i* of *n* (a group value, a signal).

    tab10 in order up to ten categories. Beyond that, viridis spaced evenly
    over 0.1 to 0.9, so every category keeps a colour of its own: the plots
    sampled tab10 at ``linspace(0, 1, n)`` and took ``[i % 10]``, which for 12
    temperatures gave 9 colours, the first two groups the same one. Groups are
    sorted, so a gradient also reads in their order.
    """
    if n <= len(TAB10):
        return TAB10[i % len(TAB10)]
    return viridis(0.1 + 0.8 * i / (n - 1))


RDYLGN_STOPS: list[RGB] = [
    (0.647059, 0.000000, 0.149020), (0.708574, 0.059054, 0.150250), (0.770088, 0.118108, 0.151480),
    (0.831603, 0.177163, 0.152710), (0.872126, 0.249212, 0.180930), (0.907805, 0.324260, 0.215379),
    (0.943483, 0.399308, 0.249827), (0.963783, 0.477432, 0.285813), (0.974856, 0.557401, 0.322722),
    (0.985928, 0.637370, 0.359631), (0.992695, 0.709266, 0.402999), (0.993925, 0.770780, 0.454671),
    (0.995156, 0.832295, 0.506344), (0.996386, 0.887966, 0.561092), (0.997616, 0.926105, 0.625067),
    (0.998847, 0.964245, 0.689043), (0.997078, 0.998770, 0.745021), (0.950327, 0.979085, 0.681046),
    (0.903576, 0.959400, 0.617070), (0.856824, 0.939715, 0.553095), (0.796078, 0.913572, 0.509573),
    (0.733333, 0.886505, 0.468973), (0.670588, 0.859439, 0.428374), (0.596847, 0.827297, 0.409765),
    (0.518108, 0.792849, 0.401153), (0.439369, 0.758401, 0.392541), (0.353249, 0.718416, 0.376547),
    (0.259746, 0.672895, 0.353172), (0.166244, 0.627374, 0.329796), (0.091965, 0.577624, 0.304114),
    (0.059977, 0.518570, 0.273356), (0.027989, 0.459516, 0.242599), (0.000000, 0.407843, 0.215686),
]

COOLWARM_STOPS: list[RGB] = [
    (0.229806, 0.298718, 0.753683), (0.266381, 0.353304, 0.801637), (0.304174, 0.406945, 0.845263),
    (0.343278, 0.459354, 0.884122), (0.383662, 0.510183, 0.917831), (0.425199, 0.559058, 0.946061),
    (0.467678, 0.605591, 0.968546), (0.510824, 0.649397, 0.985079), (0.554312, 0.690097, 0.995516),
    (0.597777, 0.727330, 0.999777), (0.640828, 0.760752, 0.997846), (0.683056, 0.790043, 0.989768),
    (0.724041, 0.814910, 0.975651), (0.763363, 0.835092, 0.955658), (0.800601, 0.850358, 0.930008),
    (0.835345, 0.860514, 0.898970), (0.867428, 0.864377, 0.862602), (0.899543, 0.847500, 0.817789),
    (0.925563, 0.825517, 0.771136), (0.945540, 0.798606, 0.723105), (0.959518, 0.766973, 0.674145),
    (0.967544, 0.730850, 0.624685), (0.969683, 0.690484, 0.575138), (0.966017, 0.646130, 0.525890),
    (0.956653, 0.598034, 0.477302), (0.941728, 0.546413, 0.429707), (0.921406, 0.491420, 0.383408),
    (0.895885, 0.433075, 0.338681), (0.865391, 0.371128, 0.295769), (0.830187, 0.304733, 0.254891),
    (0.790562, 0.231397, 0.216242), (0.746838, 0.140021, 0.179996), (0.705673, 0.015556, 0.150233),
]

PASTEL1: list[RGB] = [
    (0.984314, 0.705882, 0.682353),
    (0.701961, 0.803922, 0.890196),
    (0.800000, 0.921569, 0.772549),
    (0.870588, 0.796078, 0.894118),
    (0.996078, 0.850980, 0.650980),
    (1.000000, 1.000000, 0.800000),
    (0.898039, 0.847059, 0.741176),
    (0.992157, 0.854902, 0.925490),
    (0.949020, 0.949020, 0.949020),
]


def _interpolate(stops: list[RGB], t: float) -> RGB:
    t = max(0.0, min(1.0, float(t)))
    pos = t * (len(stops) - 1)
    i = int(pos)
    if i >= len(stops) - 1:
        return stops[-1]
    frac = pos - i
    r0, g0, b0 = stops[i]
    r1, g1, b1 = stops[i + 1]
    return (r0 + frac * (r1 - r0),
            g0 + frac * (g1 - g0),
            b0 + frac * (b1 - b0))


def rdylgn(t: float) -> RGB:
    """The corner yield matrix's colour for a yield fraction *t* in [0, 1]."""
    return _interpolate(RDYLGN_STOPS, t)


def coolwarm(t: float) -> RGB:
    """The correlation heatmap's colour; *t* = (r + 1) / 2 in [0, 1]."""
    return _interpolate(COOLWARM_STOPS, t)


def pastel1_samples(n: int) -> list[RGB]:
    """The fail breakdown's *n* slice colours: ``cm.Pastel1(linspace(0, 1, n))``.

    A listed colormap maps a float x to entry ``int(x * 9)`` (the last for
    1.0), so the samples repeat and skip entries the way the figure's do.
    """
    if n <= 0:
        return []
    xs = [0.0] if n == 1 else [k / (n - 1) for k in range(n)]
    return [PASTEL1[min(int(x * len(PASTEL1)), len(PASTEL1) - 1)] for x in xs]

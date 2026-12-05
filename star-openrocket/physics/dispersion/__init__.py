"""Monte Carlo landing dispersion. docs/MONTE-CARLO-DISPERSION-PLAN.md.

    from physics.dispersion import DispersionSpec, run_dispersion
    result = run_dispersion(DispersionSpec.model_validate(doc))

`spec` says what is uncertain and how (every spread with its source);
`run` draws and flies the samples; `stats` turns the landing cloud into
ellipses, density contours and a ranked search grid; `export` writes CSV,
KML and the report.
"""

from physics.dispersion.dists import Dist  # noqa: F401
from physics.dispersion.run import (  # noqa: F401
    DISPERSION_VERSION,
    DispersionResult,
    run_dispersion,
)
from physics.dispersion.spec import DispersionSpec  # noqa: F401

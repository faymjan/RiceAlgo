"""Central place to define pytest markers for slow integration-ish tests.

We keep this tiny module so test files can do:

    from tests._slow_markers import slow

instead of importing pytest everywhere just for marking.
"""

from __future__ import annotations

import pytest

slow = pytest.mark.slow
raster_io = pytest.mark.raster_io

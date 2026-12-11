import os
import numpy as np
import rasterio
from prescription_service import generate_prescription
sel = os.path.join('resources','input','real_multi_band.tif')
print('input', sel)
res = generate_prescription(sel, output_root='resources/output', skip_classification=True, levels=3)
out = res['fertilizer_f_tif']
print('out', out)
with rasterio.open(out) as s:
    a = s.read(1).astype('float32')
    m = np.isfinite(a)
    print('crs', s.crs)
    print('shape', a.shape)
    print('valid_pixels', int(m.sum()))
    if m.any():
        print('min', float(np.nanmin(a[m])))
        print('max', float(np.nanmax(a[m])))
        print('mean', float(np.nanmean(a[m])))
        print('std', float(np.nanstd(a[m])))
        uniq = np.unique(a[m])
        print('uniq_count', int(uniq.size))
        print('uniq_first10', uniq[:10])

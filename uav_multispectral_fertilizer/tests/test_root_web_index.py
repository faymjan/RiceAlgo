from fastapi.testclient import TestClient

import web_app


def test_root_serves_web_index_html():
    client = TestClient(web_app.app)
    resp = client.get('/')
    assert resp.status_code == 200
    assert 'text/html' in resp.headers.get('content-type', '')
    body = resp.text
    assert '水稻多光谱追肥调控平台' in body
    assert '<meta name="referrer"' not in body
    assert '处方生成引擎' in body
    assert '散装单波段影像 (4-5个 TIF)' in body
    assert '/api/start-prescription' in body
    leaflet_css = 'https://cdn.staticfile.net/leaflet/1.9.4/leaflet.min.css'
    leaflet_js = 'https://cdn.staticfile.net/leaflet/1.9.4/leaflet.min.js'
    assert leaflet_css in body
    assert leaflet_js in body
    assert body.index(leaflet_css) < body.index(leaflet_js)
    assert 'chroma.min.js' not in body
    assert 'proj4' not in body
    assert 'georaster' not in body
    assert 'new GeoRasterLayer' not in body
    assert 'parseGeoraster' not in body
    assert 'fertilizer_overlay_png_url' in body
    assert 'L.imageOverlay(pngUrl, bounds, { opacity: 0.85 })' in body
    assert 'id="pageStatus"' in body
    assert 'id="resultStatus"' in body
    assert 'setInlineStatus(' in body
    assert 'setPageStatus(' in body
    assert 'setResultStatus(' in body
    assert '请先上传单张多光谱影像，再启动智能诊断。' in body
    assert '散装模式需同时提供 R、G、RE、NIR 四个波段文件。' in body
    assert '请填写自定义肥料的含氮量百分比。' in body
    assert '引擎拒载:' in body
    assert '网络错误:' in body
    assert '未能获取完整的处方图贴图数据' in body
    assert 'alert(' not in body
    assert '解析面积:' not in body
    assert '处方极值:' in body
    assert 'rice_fertilizer_prescription_tif_10mb_url' not in body
    assert 'rice_fertilizer_prescription_tif_url' in body
    assert '当前临时使用 Esri 卫星底图' in body
    assert 'server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}' in body
    assert '已临时切换/保持为 Esri 卫星底图' in body
    assert 'toggleGaodeHybridLayer' in body
    assert 'my-pro-control-panel' in body
    assert 'panel-field' in body
    assert 'panel-action' in body
    assert 'download-links' in body
    assert 'interactive-controls' not in body
    assert 'toggleCustomN()' in body
    assert 'id="customNArea"' in body
    assert 'id="customN"' in body
    assert 'mono_ammonium_phosphate' in body
    assert 'nitrogen_percent' in body
    assert '/api/download-pack/prescription_machine/${taskPath}' in body
    assert '/api/download-zip/${taskPath}' in body
    assert '/api/download-pack/prescription_machine/${currentTaskId}' not in body
    assert '/api/download-zip/${currentTaskId}' not in body
    assert "const outputDirRel = (metadata.output_dir_rel || result?.output_dir_rel || '').toString().replace(/\\\\/g, '/').replace(/\\/+$/, '');" in body
    assert "const outputDirBasename = outputDirRel ? outputDirRel.split('/').pop() : '';" in body
    assert '下载农机处方包 (TIF+TFW)' in body
    assert '一键打包全部 (ZIP)' in body
    assert "document.getElementById('downloadLinks').innerHTML = ''" in body
    assert "document.getElementById('levelRanges').value = ''" in body
    assert 'clearInterval(pollTimer)' in body
    assert 'normalizeBounds(' not in body
    assert 'mountMapOverlay(' not in body
    assert 'mapStatus' not in body
    assert 'const resolvedResult = result?.download_groups || result?.stats' in body
    assert 'const ext = resolvedResult.extensions || {};' in body
    assert "(result?.result || result?.data || {})" in body
    assert 'const pngUrl = resolvedResult?.fertilizer_overlay_png_url' in body
    assert '|| resolvedResult?.fertilizer_overlay_png?.url' in body
    assert '|| rasters.fertilizer_overlay_png_url;' in body
    assert 'const bounds = stats.bounds;' in body
    assert 'const overlayDiagnostic = stats.overlay_diagnostic || {};' in body
    assert "const diagnosticText = overlayDiagnostic.message || '';" in body
    assert '后端诊断：' in body

from __future__ import annotations
import json, logging, sys, types
from datetime import datetime, timezone
from pathlib import Path
import pytest
import requests
from fastapi.testclient import TestClient
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import satellite_acquisition as acquisition
import rx_service
import web_app
from config import PrescriptionError
from test_satellite_acquisition_cache import _raster

SENTINEL = 'TEST_SATELLITE_SECRET_DO_NOT_LEAK'
AOI = {'type':'Polygon','coordinates':[[[120,31],[120.01,31],[120.01,31.01],[120,31.01],[120,31]]]}

class Response:
    def __init__(self,status=200,payload=None,content=b''):
        self.status_code=status;self.payload=payload;self.content=content;self.headers={}
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def raise_for_status(self):
        if self.status_code>=400:raise requests.HTTPError('https://example.test/asset?sig='+SENTINEL,response=self)
    def iter_content(self,**kwargs):yield self.content
    def json(self):return self.payload

@pytest.mark.parametrize('query',['sig','X-Amz-Signature','token','api_key','key','access_token'])
def test_signed_url_not_persisted_and_signature_rotation_reuses_cache(tmp_path,monkeypatch,query):
    source=tmp_path/'source.tif';_raster(source)
    monkeypatch.setenv('SATELLITE_CACHE_ROOT',str(tmp_path/'cache'))
    calls=[]
    def get(url,**kwargs):calls.append(url);return Response(content=source.read_bytes())
    monkeypatch.setattr(acquisition.requests,'get',get)
    provider=acquisition.Element84EarthSearchProvider()
    args=dict(scene_id='scene',asset_id='red',acquired_at='2026-09-01')
    first=provider.materialize_asset(**args,href='https://example.test/asset?'+query+'='+SENTINEL,metadata={'secret':SENTINEL})
    second=provider.materialize_asset(**args,href='https://example.test/asset?'+query+'=ROTATED_FAKE')
    assert second['source_mode']=='CACHE' and len(calls)==1
    for path in (tmp_path/'cache').rglob('*.json'):
        assert SENTINEL not in path.read_text() and 'ROTATED_FAKE' not in path.read_text()
        assert str(source) not in path.read_text()
    assert '?' not in first['href']

@pytest.mark.parametrize('status,expected_calls',[(401,1),(403,1),(404,1),(429,3),(500,3),(503,3)])
def test_download_failure_retry_boundary_and_safe_exception(tmp_path,monkeypatch,caplog,status,expected_calls):
    monkeypatch.setenv('SATELLITE_ACQUISITION_RETRIES','3');monkeypatch.setattr(acquisition.time,'sleep',lambda _:None)
    calls=[]
    def get(*args,**kwargs):calls.append(1);return Response(status=status)
    monkeypatch.setattr(acquisition.requests,'get',get)
    with pytest.raises(PrescriptionError) as caught:acquisition._download('https://example.test/asset?sig='+SENTINEL,tmp_path/'part')
    assert len(calls)==expected_calls
    assert str(status) in str(caught.value)
    logging.getLogger('test.satellite').warning('%s',caught.value)
    assert SENTINEL not in caplog.text and SENTINEL not in repr(caught.value)

@pytest.mark.parametrize('error',[requests.Timeout,requests.ConnectionError,requests.exceptions.ChunkedEncodingError])
def test_transport_exception_never_forwards_signed_url(tmp_path,monkeypatch,error):
    monkeypatch.setenv('SATELLITE_ACQUISITION_RETRIES','1')
    def get(*args,**kwargs):raise error('https://example.test/asset?sig='+SENTINEL)
    monkeypatch.setattr(acquisition.requests,'get',get)
    with pytest.raises(PrescriptionError) as caught:acquisition._download('https://example.test/asset',tmp_path/'part')
    assert SENTINEL not in str(caught.value) and error.__name__ in caught.value.detail

@pytest.mark.parametrize('payload,ready',[({'conformsTo':['http://www.opengis.net/spec/ogcapi-features-1/1.0/conf/core']},True),({},False),({'conformsTo':[]},False)])
def test_health_does_not_invent_asset_readiness(monkeypatch,tmp_path,payload,ready):
    monkeypatch.setenv('SATELLITE_CACHE_ROOT',str(tmp_path/'cache'))
    monkeypatch.setattr(acquisition.requests,'get',lambda *a,**k:Response(payload=payload))
    health=acquisition.Element84EarthSearchProvider().health()
    assert health['PROVIDER_SEARCH_READY'] is ready
    assert health['PROVIDER_ASSET_READY']=='NOT_PROBED'


def install_scenes(monkeypatch,items=None,fail=False):
    module=types.ModuleType('pystac_client')
    class Catalog:
        def search(self,**kwargs):
            assert kwargs['query']['eo:cloud_cover']['lte']==15
            return types.SimpleNamespace(items=lambda:items or [])
    class Client:
        @staticmethod
        def open(url,**kwargs):
            assert kwargs['timeout'][0]<=30
            if fail:raise requests.ConnectionError('https://example.test/stac?token='+SENTINEL)
            return Catalog()
    module.Client=Client;monkeypatch.setitem(sys.modules,'pystac_client',module)


def item(name,cloud,day):
    return types.SimpleNamespace(id=name,datetime=datetime(2026,9,day,tzinfo=timezone.utc),properties={'eo:cloud_cover':cloud},assets={name:types.SimpleNamespace(href='https://example.test/'+name) for name in ['red','rededge1','nir']},get_self_href=lambda:'https://example.test/scene?sig='+SENTINEL)


def test_scene_candidates_real_metadata_and_no_pixel_quality_claim(monkeypatch):
    install_scenes(monkeypatch,[item('one',2,1),item('two',8,2)])
    response=TestClient(web_app.app).post('/api/satellite/scenes',json={'aoi_geojson':AOI,'date_start':'2026-09-01','date_end':'2026-09-02'})
    assert response.status_code==200
    data=response.json()['data'];assert len(data['candidate_scenes'])==2
    assert {row['id'] for row in data['candidate_scenes']}=={'one','two'}
    assert all(row['quality_status']=='NOT_EVALUATED_UNTIL_CLIP' for row in data['candidate_scenes'])
    assert not data['raster_acquired'] and SENTINEL not in response.text


def test_no_scene_is_explicit_metadata_outcome(monkeypatch):
    install_scenes(monkeypatch)
    data=rx_service.list_sentinel2_candidates(AOI,'2026-09-01','2026-09-02')
    assert data['available'] is False and data['code']=='STAC_SCENE_NOT_FOUND'


def test_provider_failure_api_and_logging_remain_sanitized(monkeypatch,caplog):
    install_scenes(monkeypatch,fail=True)
    response=TestClient(web_app.app).post('/api/satellite/scenes',json={'aoi_geojson':AOI,'date_start':'2026-09-01','date_end':'2026-09-02'})
    assert response.status_code==502 and response.json()['code']=='SATELLITE_DATA_SOURCE_UNAVAILABLE'
    assert SENTINEL not in response.text+caplog.text

@pytest.mark.parametrize('start,end',[('bad','2026-09-01'),('2026-09-02','2026-09-01')])
def test_invalid_dates_fail_before_provider(monkeypatch,start,end):
    install_scenes(monkeypatch,fail=True)
    with pytest.raises(PrescriptionError,match='DATE_RANGE_INVALID'):rx_service.list_sentinel2_candidates(AOI,start,end)

@pytest.mark.parametrize('aoi',[{'type':'Point','coordinates':[120,31]},{'type':'Polygon','coordinates':[[[200,31],[201,31],[201,32],[200,31]]]}])
def test_invalid_aoi_fails_before_provider(monkeypatch,aoi):
    install_scenes(monkeypatch,fail=True)
    with pytest.raises(PrescriptionError,match='AOI_'):rx_service.list_sentinel2_candidates(aoi,'2026-09-01','2026-09-02')


def test_public_reference_never_contains_local_path_or_userinfo(tmp_path):
    assert acquisition.public_source_reference(str(tmp_path / 'a.tif'))==''
    assert acquisition.public_source_reference('https://user:password@example.test/a?sig='+SENTINEL+'#secret')=='https://example.test/a'


def test_production_mock_scheme_is_rejected(tmp_path,monkeypatch):
    monkeypatch.setenv('SATELLITE_CACHE_ROOT',str(tmp_path/'cache'))
    with pytest.raises(PrescriptionError,match='SATELLITE_ASSET_UNAVAILABLE'):
        acquisition.Element84EarthSearchProvider().materialize_asset(scene_id='s',asset_id='a',href='mock://asset',acquired_at='2026-09-01')


@pytest.mark.parametrize('mode',['auto','upload'])
def test_formal_routes_reject_cloud_dispatch_before_computation(mode):
    client=TestClient(web_app.app)
    if mode=='auto':
        response=client.post('/api/gen-rx-from-auto',json={'aoi_geojson':AOI,'date_start':'2026-09-01','date_end':'2026-09-02','push_mode':'dji_cloud','drone_sn':'test'})
    else:
        response=client.post('/api/gen-rx-from-upload',data={'clip_aoi_geojson':json.dumps(AOI),'push_mode':'dji_cloud','drone_sn':'test'})
    assert response.status_code==400
    assert response.json()['code']=='SATELLITE_CLOUD_DISPATCH_UNAVAILABLE'


def test_unavailable_preferred_scene_fails_before_acquisition(monkeypatch,tmp_path):
    install_scenes(monkeypatch,[item('one',2,1)])
    with pytest.raises(PrescriptionError,match='STAC_PREFERRED_SCENE_UNAVAILABLE'):
        rx_service.fetch_and_clip_sentinel2_stac(AOI,'2026-09-01','2026-09-02',str(tmp_path/'out.tif'),preferred_scene_id='missing')


def test_legacy_manifest_invalidates_cache_without_reusing_raw_provenance(tmp_path,monkeypatch):
    monkeypatch.setenv('SATELLITE_CACHE_ROOT',str(tmp_path/'cache'))
    source=tmp_path/'source.tif';_raster(source)
    provider=acquisition.Element84EarthSearchProvider()
    args=dict(scene_id='s',asset_id='red',href=str(source),acquired_at='2026-09-01')
    first=provider.materialize_asset(**args)
    manifest=Path(first['local_path']).parent/'manifest.json'
    body=json.loads(manifest.read_text());body.pop('manifest_version');manifest.write_text(json.dumps(body))
    assert provider.materialize_asset(**args)['source_mode']=='ONLINE'
    assert json.loads(manifest.read_text())['manifest_version']==2

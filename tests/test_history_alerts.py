import sqlite3
import time
from unittest.mock import Mock

import pytest

from app.alerts import Alerts
from app.config import Preferences
from app.metrics import metric
from app.monitoring import Monitor
from app.storage import Store


def test_sqlite_insert_timestamps_ranges_aggregation_and_peaks(tmp_path):
    db=Store(tmp_path/'test.sqlite3')
    for ts,value in [(120,40),(122,90),(180,50),(200,60)]:
        db.insert(ts,{'gpu.temperature':value,'missing':None})
    raw=db.history(120,180,10)
    assert raw['points'][0]['values']['gpu.temperature']==65
    assert raw['points'][0]['max']['gpu.temperature']==90
    assert 'missing' not in raw['points'][0]['values']
    assert raw['points'][-1]['ts']==180
    summary=db.history(0,1800,10)
    assert summary['resolution']=='minute summaries'
    assert max(p['max']['gpu.temperature'] for p in summary['points'])==90
    assert not db.history(1000,1200)['points']


def test_retention_full_and_aggregated(tmp_path):
    db=Store(tmp_path/'test.sqlite3');now=40*86400
    for age in (1,8,31):db.insert(now-age*86400,{'cpu.utilization':20})
    db.event('alert','GPU','warning','Old',ts=now-31*86400)
    db.retain(7,30,now)
    with db.connect() as connection:
        assert connection.execute('SELECT COUNT(*) FROM samples').fetchone()[0]==1
        assert connection.execute('SELECT COUNT(*) FROM summaries').fetchone()[0]==2
        assert connection.execute('SELECT COUNT(*) FROM events').fetchone()[0]==0


def test_event_deduplication(tmp_path):
    db=Store(tmp_path/'test.sqlite3')
    for _ in range(3):db.event('windows','WHEA','critical','Error',dedupe='record1')
    assert len(db.events())==1


def test_epoch_zero_is_preserved(tmp_path):
    db=Store(tmp_path/'test.sqlite3')
    db.insert(0,{'cpu.utilization':10})
    db.event('monitoring','test','info','Epoch zero',ts=0)
    assert db.events(start=0,end=0)[0]['ts']==0
    assert db.history(0,1)['points'][0]['ts']==0


def test_threshold_confirmation_hysteresis_missing_and_no_storm():
    emit=Mock();alerts=Alerts(emit);p=Preferences(confirmation_samples=2)
    check=lambda value,now:alerts.check('gpu','GPU',value,80,88,p,now)
    check(81,1);assert not emit.called
    check(81,3);assert emit.call_count==1
    check(None,5);assert alerts.active()[0]['measurement_unavailable']
    check(79,7);check(79,9);assert emit.call_count==1
    check(75,11);check(75,13);assert emit.call_count==2
    assert emit.call_args.args[4]['recovery'] is True
    check(81,15);check(81,17);assert emit.call_count==2
    check(90,19);check(90,21);assert emit.call_count==3
    for t in range(23,60):check(90,t)
    assert emit.call_count==3


def test_missing_temperature_does_not_trigger_or_recover():
    emit=Mock();alerts=Alerts(emit);p=Preferences(confirmation_samples=1)
    alerts.check('gpu','GPU',None,80,88,p,100);emit.assert_not_called()
    alerts.check('gpu','GPU',90,80,88,p,102)
    alerts.check('gpu','GPU',None,80,88,p,104)
    assert len(alerts.active())==1


def mock_collectors(monitor):
    monitor.gpu=Mock();monitor.gpu.collect.return_value=dict(status='ok',devices=[])
    monitor.system=Mock();monitor.system.collect.return_value=dict(cpu={'utilization':15},ram={'used':20,'percent':30})
    monitor.disks=Mock();monitor.disks.collect.return_value=dict(drives=[])


def test_sensor_collection_failure_and_recovery(settings):
    db=Store(settings.data_dir/'test.sqlite3');monitor=Monitor(settings,db);mock_collectors(monitor)
    monitor.gpu.collect.side_effect=[RuntimeError('sensor disconnected'),dict(status='ok',devices=[])]
    monitor.sample();assert monitor.current()['cpu']['utilization']==15
    assert monitor.current()['gpu']['status']=='backend_failure'
    monitor.sample();assert monitor.current()['gpu']['status']=='ok'
    assert len(db.history(time.time()-60,time.time())['points'])>=1
    assert any(e['detail'].get('recovery') for e in db.events())


def test_database_error_does_not_stop_live_collection(settings,monkeypatch):
    db=Store(settings.data_dir/'test.sqlite3');monitor=Monitor(settings,db);mock_collectors(monitor)
    original=db.insert
    monkeypatch.setattr(db,'insert',Mock(side_effect=sqlite3.OperationalError('read only')))
    monitor.sample();assert monitor.current()['database']['status']=='error'
    assert monitor.current()['cpu']['utilization']==15
    monkeypatch.setattr(db,'insert',original);monitor.sample()
    assert monitor.current()['database']['status']=='ok'


def test_stale_snapshot_heartbeat(settings):
    db=Store(settings.data_dir/'test.sqlite3');monitor=Monitor(settings,db);mock_collectors(monitor)
    monitor.sample();monitor.snapshot_at-=100
    assert monitor.current()['status']=='stale'

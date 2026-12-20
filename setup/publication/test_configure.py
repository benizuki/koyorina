"""Provisioning regressions without a live cluster."""
import importlib.util
import json
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('publication_configure', Path(__file__).with_name('configure.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_existing_secret_unchanged():
    old = {'data': {'token': 'YWJj'}, 'type': 'Opaque'}
    with patch.object(module, 'run', return_value=json.dumps(old)) as run:
        module.upsert_secret(['kubectl'], 'ns', 'name', {'token': 'abc'})
    assert run.call_count == 1


def test_secret_update_uses_resource_version_without_apply_annotation():
    old = {'data': {'token': 'b2xk'}, 'metadata': {'resourceVersion': '42'}}
    with patch.object(module, 'run', side_effect=[json.dumps(old), '']) as run:
        module.upsert_secret(['kubectl'], 'ns', 'name', {'token': 'new'})
    command, payload = run.call_args.args
    assert command == ['kubectl', 'replace', '-f', '-']
    assert json.loads(payload)['metadata']['resourceVersion'] == '42'
    assert 'annotations' not in json.loads(payload)['metadata']


def registry_values(**publication):
    return {'appRegistryHost': 'registry.example.com:5000', 'publication': publication}


def test_registry_credentials_are_stored_for_build_and_published(tmp_path):
    (tmp_path / 'ca').write_text('ca-pem')
    cfg = tmp_path / 'credentials.json'
    cfg.write_text(json.dumps({'username': 'builder', 'password': 'secret', 'ca_file': str(tmp_path / 'ca')}))
    with patch.object(module, 'upsert_secret') as update:
        module.configure_registry(['kubectl'], 'app', registry_values(), cfg)
    calls = [(call.args[1], call.args[2], call.args[3]) for call in update.call_args_list]
    assert [(ns, name) for ns, name, _ in calls] == [
        ('app-build', 'registry-push'), ('app-published', 'registry-push'), ('app-build', 'registry-ca')]
    docker = json.loads(calls[0][2]['.dockerconfigjson'])
    assert list(docker['auths']) == ['registry.example.com:5000']
    assert calls[2][2] == {'ca.crt': 'ca-pem'}


def test_registry_without_ca_or_over_http_stores_only_credentials(tmp_path):
    cfg = tmp_path / 'credentials.json'
    cfg.write_text(json.dumps({'username': 'builder', 'password': 'secret', 'ca_file': str(tmp_path / 'missing')}))
    with patch.object(module, 'upsert_secret') as update:
        module.configure_registry(['kubectl'], 'app', registry_values(registryHttp=True), cfg)
    assert all('ca.crt' not in call.args[3] for call in update.call_args_list)
    cfg.write_text(json.dumps({'username': 'builder', 'password': 'secret'}))
    with patch.object(module, 'upsert_secret') as update:
        module.configure_registry(['kubectl'], 'app', registry_values(), cfg)
    assert len(update.call_args_list) == 2


def test_invalid_registry_credentials_are_rejected(tmp_path):
    cfg = tmp_path / 'credentials.json'
    cfg.write_text(json.dumps({'username': 'bad user', 'password': 'secret'}))
    with patch.object(module, 'upsert_secret') as update, __import__('pytest').raises(SystemExit):
        module.configure_registry(['kubectl'], 'app', registry_values(), cfg)
    assert not update.called


def test_node_transport_reapply_preserves_ui_http_selection():
    stored = {'metadata': {'resourceVersion': '7'},
        'data': {'transport': json.dumps({'host': 'registry.test:30500', 'http': True})}}
    values = {'appRegistryKind': 'private', 'appRegistryHost': 'registry.test:30500',
        'publication': {'registryHttp': False}}
    with patch.object(module, 'run', return_value=json.dumps(stored)) as call:
        module.configure_node_transport(['kubectl'], 'koyorina', values)
    assert call.call_count == 1
    values['appRegistryHost'] = 'replacement.test:30500'
    with patch.object(module, 'run', side_effect=[json.dumps(stored), '']) as call:
        module.configure_node_transport(['kubectl'], 'koyorina', values)
    command, payload = call.call_args.args
    assert command == ['kubectl', 'replace', '-f', '-']
    assert json.loads(payload)['metadata']['resourceVersion'] == '7'
    assert json.loads(json.loads(payload)['data']['transport']) == {
        'host': 'replacement.test:30500', 'http': False}

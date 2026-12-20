"""Configure publication on an existing Koyorina k3s installation. Run on the operator's host."""
import argparse
import base64
import json
from pathlib import Path
import re
import secrets
import subprocess
import yaml

ROOT = Path(__file__).resolve().parents[2]


def run(command, payload=None):
    result = subprocess.run(command, input=payload, text=True, capture_output=True)
    if result.returncode:
        raise SystemExit('Operation failed; inspect target cluster/configuration (credential output suppressed).')
    return result.stdout


def upsert_secret(kube, namespace, name, data, secret_type='Opaque'):
    encoded = {key: base64.b64encode(value.encode()).decode() for key, value in data.items()}
    existing = run([*kube, '-n', namespace, 'get', 'secret', name, '--ignore-not-found', '-o', 'json'])
    old = json.loads(existing) if existing.strip() else None
    if old and old.get('data') == encoded and old.get('type', 'Opaque') == secret_type:
        return
    doc = {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': name, 'namespace': namespace},
           'type': secret_type, 'data': encoded}
    if old:
        doc['metadata']['resourceVersion'] = old['metadata']['resourceVersion']
    run([*kube, 'replace' if old else 'create', '-f', '-'], json.dumps(doc))


def configure_registry(kube, release, values, credential_path):
    """Store push/pull credentials (and the CA for TLS) for a registry the operator provides."""
    pub = values['publication']
    cfg = json.loads(credential_path.read_text())
    username, password = cfg['username'], cfg['password']
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', username) or not password or '\n' in password:
        raise SystemExit('Invalid registry credentials')
    host = values['appRegistryHost'].split('/')[0]
    auth = base64.b64encode((username + ':' + password).encode()).decode()
    docker = json.dumps({'auths': {host: {'auth': auth}}})
    for ns in [release + '-build', release + '-published']:
        upsert_secret(kube, ns, pub.get('registrySecret', 'registry-push'), {'.dockerconfigjson': docker}, 'kubernetes.io/dockerconfigjson')
    # A registry with a publicly trusted certificate needs no CA file.
    if not pub.get('registryHttp', False) and cfg.get('ca_file'):
        upsert_secret(kube, release + '-build', pub.get('registryCaSecret') or 'registry-ca',
                      {'ca.crt': Path(cfg['ca_file']).read_text()})


def configure_node_transport(kube, release, values):
    """Keep a UI-selected protocol on reapply; initialize only new/replaced registry hosts."""
    if values.get('appRegistryKind') != 'private':
        return
    name, namespace = 'registry-pull-transport', release + '-build'
    response = run([*kube, '-n', namespace, 'get', 'configmap', name, '--ignore-not-found', '-o', 'json'])
    existing = json.loads(response) if response.strip() else None
    host = values['appRegistryHost']
    if existing and json.loads(existing['data']['transport']).get('host') == host:
        return
    document = {'apiVersion': 'v1', 'kind': 'ConfigMap',
        'metadata': {'name': name, 'namespace': namespace},
        'data': {'transport': json.dumps({'host': host, 'http': values['publication'].get('registryHttp', False)})}}
    if existing:
        document['metadata']['resourceVersion'] = existing['metadata']['resourceVersion']
    run([*kube, 'replace' if existing else 'create', '-f', '-'], json.dumps(document))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release', default='koyorina')
    parser.add_argument('--context', required=True)
    parser.add_argument('--values', type=Path, required=True)
    parser.add_argument('--render-only', action='store_true')
    parser.add_argument('--registry-credentials', type=Path)
    args = parser.parse_args()
    if not re.fullmatch(r'[a-z](?:[a-z0-9-]{0,42}[a-z0-9])?', args.release):
        raise SystemExit('Invalid release name')
    values = yaml.safe_load(args.values.read_text())
    pub = values.get('publication', {})
    if not pub.get('enabled'):
        raise SystemExit('publication.enabled=true is required')
    rendered = run(['helm', 'template', args.release, str(Path(__file__).resolve().parents[1] / 'helm/koyorina'),
        '-f', str(args.values), '--show-only', 'templates/publication.yaml',
        *(['--show-only', 'templates/publication-registry-node.yaml'] if values.get('appRegistryKind') == 'private' else [])])
    if args.render_only:
        print(rendered)
        return
    kube = ['kubectl', '--context', args.context]
    docs = [d for d in yaml.safe_load_all(rendered) if d]
    # Namespace first; no image jobs or application workloads are submitted here.
    for doc in docs:
        if doc['kind'] == 'Namespace':
            run([*kube, 'apply', '-f', '-'], json.dumps(doc))
    if args.registry_credentials:
        configure_registry(kube, args.release, values, args.registry_credentials)
    def token(namespace, name, key):
        response = run([*kube, '-n', namespace, 'get', 'secret', name, '--ignore-not-found', '-o', 'json'])
        if not response.strip():
            return None
        data = json.loads(response).get('data', {})
        if key not in data:
            raise SystemExit('Existing publication credential is malformed; no overwrite performed.')
        return base64.b64decode(data[key]).decode()
    build_ns = args.release + '-build'
    configure_node_transport(kube, args.release, values)
    pairs = [(build_ns, 'publication-controller-auth', 'token'),
             (args.release, args.release + '-publication-client', 'PUBLICATION_CONTROLLER_TOKEN')]
    existing = [token(*item) for item in pairs]
    found = [value for value in existing if value]
    if found and (len(set(found)) != 1 or len(found[0]) < 32):
        raise SystemExit('Existing publication credentials differ or are too short; no overwrite performed.')
    shared = found[0] if found else secrets.token_urlsafe(48)
    for (ns, name, key), old in zip(pairs, existing):
        if not old:
            run([*kube, 'create', '-f', '-'], json.dumps({'apiVersion': 'v1', 'kind': 'Secret',
                'metadata': {'name': name, 'namespace': ns}, 'stringData': {key: shared}}))
    for doc in docs:
        if doc['kind'] != 'Namespace':
            run([*kube, 'apply', '-f', '-'], json.dumps(doc))
    # Legacy manifest installations use the same configuration as the Helm deployment.
    env = [{'name': 'PUBLICATION_ENABLED', 'value': 'true'},
        {'name': 'PUBLICATION_CONTROLLER_URL', 'value': f'http://{args.release}-publish-controller.{build_ns}.svc:8080'},
        {'name': 'PUBLICATION_CONTROLLER_TOKEN', 'valueFrom': {'secretKeyRef': {
            'name': args.release + '-publication-client', 'key': 'PUBLICATION_CONTROLLER_TOKEN'}}},
        {'name': 'APP_REGISTRY_KIND', 'value': values['appRegistryKind']},
        {'name': 'APP_REGISTRY_HOST', 'value': values['appRegistryHost']},
        {'name': 'APP_REGISTRY_SCANNING_ENABLED', 'value': str(pub.get('scanningEnabled', False)).lower()}]
    run([*kube, '-n', args.release, 'patch', 'deployment', args.release, '--type=strategic', '--patch-file=/dev/stdin'],
        json.dumps({'spec': {'template': {'spec': {'containers': [{'name': 'app', 'env': env}]}}}}))
    print('Publication resources configured. Run preflight and smoke tests before publishing an app.')


if __name__ == '__main__':
    main()

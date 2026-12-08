#!/usr/bin/env python3
"""Test Rook's post-rendered rules with synthetic manager overlap (PyYAML).

Pass vmalert-tool and the unpatched prometheus-ceph-rules YAML from the
deployed Rook chart (or the same tag's deploy/examples/monitoring/localrules.yaml).
Requires kustomize on PATH.
"""
from pathlib import Path
import subprocess
import sys
import tempfile

import yaml

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'kubernetes/apps/storage/rook-ceph/cluster/helmrelease.yaml'
ALERTS = {
    'CephMonDownQuorumAtRisk', 'CephMonDown', 'CephOSDDownHigh',
    'CephOSDDown', 'CephOSDHostDown', 'CephOSDFlapping',
}


def series(metric, values, *, cluster='test', **labels):
    labels = dict(cluster=cluster) | labels
    return dict(series=metric + '{' + ','.join(f'{key}="{value}"' for key, value in labels.items()) + '}',
                values=values)


def samples(metric, daemon, old, new):
    return [series(metric, old, ceph_daemon=daemon, instance='old'),
            series(metric, new, ceph_daemon=daemon, instance='new')]


def metadata(metric, daemon, old_host, new_host):
    return [series(metric, '1+0x200', ceph_daemon=daemon, instance=instance, hostname=host)
            for instance, host in [('old', old_host), ('new', new_host)] if host]


def expected(rule, description, **labels):
    return dict(exp_labels=rule['labels'] | dict(cluster='test') | labels,
                exp_annotations=dict(description=description))


def alert(name, time, *alerts):
    return dict(alertname=name, eval_time=time, exp_alerts=list(alerts))


vmalert_tool, chart_rules = (Path(arg).resolve() for arg in sys.argv[1:])
release = next(doc for doc in yaml.safe_load_all(SOURCE.read_text()) if doc['kind'] == 'HelmRelease')
patch = release['spec']['postRenderers'][0]['kustomize']['patches'][0]
with tempfile.TemporaryDirectory(prefix='ceph-rule-test-') as directory:
    path = Path(directory)
    (path / 'chart.yaml').write_bytes(chart_rules.read_bytes())
    (path / 'kustomization.yaml').write_text(yaml.safe_dump(dict(resources=['chart.yaml'], patches=[patch])))
    rendered = yaml.safe_load(subprocess.check_output(['kustomize', 'build', path], text=True))
    rules = {rule['alert']: rule for group in rendered['spec']['groups'] for rule in group['rules']
             if rule.get('alert') in ALERTS}
    assert rules.keys() == ALERTS
    for rule in rules.values():
        rule['annotations'] = {'description': rule['annotations']['description']}

    old_up = '1+0x199 _'
    inputs = samples('ceph_mon_quorum_status', 'mon.a', old_up, '0+0x200')
    inputs += samples('ceph_osd_up', 'osd.0', old_up, '0+0x200')
    inputs += samples('ceph_osd_up', 'osd.1', '0+0x199 _', '1+0x200')
    inputs += samples('ceph_osd_up', 'osd.2', '0+0x200', '1+0x200')
    inputs += metadata('ceph_mon_metadata', 'mon.a', 'host-a', 'host-a')
    inputs += metadata('ceph_osd_metadata', 'osd.0', 'host-a', 'host-b')
    for daemon in ['mon.b', 'mon.c']:
        inputs += samples('ceph_mon_quorum_status', daemon, '1+0x200', '1+0x200')
        inputs += metadata('ceph_mon_metadata', daemon, 'host-b', 'host-b')
    for name in ['MON_DOWN', 'OSD_DOWN', 'OSD_HOST_DOWN']:
        inputs += [series('ceph_health_detail', '1+0x200', instance='old', name=name),
                   series('ceph_health_detail', '1+0x200', instance='new', name=name)]
    mon_desc = 'Monitors reported out of quorum:\n- mon.a on host-a'
    osd_desc = 'OSDs reported down:\n- osd.0 (host unknown)\n- osd.2 (host unknown)'
    checks = [alert('CephMonDownQuorumAtRisk', '33m20s', expected(rules['CephMonDownQuorumAtRisk'], mon_desc)),
              alert('CephMonDown', '33m20s', expected(rules['CephMonDown'], mon_desc)),
              alert('CephOSDFlapping', '33m20s')]
    for name in ['CephOSDDownHigh', 'CephOSDDown', 'CephOSDHostDown']:
        checks += [alert(name, '29m50s'), alert(name, '33m20s', expected(rules[name], osd_desc))]

    cases = [dict(name='overlap, conflicting statuses and metadata', interval='10s', input_series=inputs,
                  alert_rule_test=checks),
             dict(name='fresh healthy samples supersede old down samples', interval='10s',
                  input_series=samples('ceph_osd_up', 'osd.0', '0+0x199 _', '1+0x200'),
                  alert_rule_test=[alert('CephOSDDownHigh', '33m20s')])]
    for total, down_count, risk_fires, down_fires in [(5, 1, False, True), (3, 1, True, True), (5, 3, True, False)]:
        for partial_metadata in [False, True]:
            inputs = [series('ceph_health_detail', '1+0x200', name='MON_DOWN')]
            inputs += [series('ceph_mon_quorum_status', f'{int(index >= down_count)}+0x200',
                              ceph_daemon=f'mon.{index}') for index in range(total)]
            if partial_metadata:
                inputs += metadata('ceph_mon_metadata', f'mon.{total - 1}', 'host-a', None)
            description = 'Monitors reported out of quorum:' + ''.join(
                f'\n- mon.{index} (host unknown)' for index in range(down_count))
            checks = [alert(name, '33m20s', expected(rules[name], description)) if fires else alert(name, '33m20s')
                      for name, fires in [('CephMonDownQuorumAtRisk', risk_fires), ('CephMonDown', down_fires)]]
            cases.append(dict(name=f'{down_count} of {total} MONs down, partial metadata: {partial_metadata}',
                              interval='10s', input_series=inputs, alert_rule_test=checks))
    for old_host, new_host, expected_host in [('host-a', 'host-a', 'host-a'),
                                              ('host-a', 'host-b', None), (None, None, None)]:
        rule = rules['CephOSDFlapping']
        flapping = ' '.join(['0', '1'] * 16)
        labels = dict(ceph_daemon='osd.0')
        location = f' on {expected_host}' if expected_host else ' (host unknown)'
        description = (f'OSD osd.0{location} is flapping (3 per minute over the last 5 minutes). '
                       'Check network latency, packet loss and MTU on the affected hosts.')
        inputs = samples('ceph_osd_up', 'osd.0', flapping, flapping)
        inputs += metadata('ceph_osd_metadata', 'osd.0', old_host, new_host)
        cases.append(dict(name=f'flapping with hosts {old_host}/{new_host}', interval='10s', input_series=inputs,
                          alert_rule_test=[alert('CephOSDFlapping', '5m10s', expected(rule, description, **labels))]))

    name = 'CephOSDFlapping'
    flapping = ' '.join(['0', '1'] * 18)
    inputs = samples('ceph_osd_up', 'osd.0', flapping, flapping)
    inputs += metadata('ceph_osd_metadata', 'osd.0', 'host-a', None)
    inputs.append(series('ceph_osd_metadata', '_x32 1+0x3', ceph_daemon='osd.0', instance='new', hostname='host-b'))
    checks = [alert(name, time, expected(rules[name],
              f'OSD osd.0{location} is flapping (3 per minute over the last 5 minutes). '
              'Check network latency, packet loss and MTU on the affected hosts.', ceph_daemon='osd.0'))
              for time, location in [('5m10s', ' on host-a'), ('5m20s', ' (host unknown)')]]
    cases.append(dict(name='hostname conflict starts while alert is firing', interval='10s',
                      input_series=inputs, alert_rule_test=checks))

    (path / 'rules.yaml').write_text(yaml.safe_dump(dict(groups=[dict(name='ceph', rules=list(rules.values()))])))
    (path / 'tests.yaml').write_text(yaml.safe_dump(dict(rule_files=['rules.yaml'], evaluation_interval='10s', tests=cases)))
    subprocess.run([vmalert_tool, 'unittest', '-files', 'tests.yaml', '-disableAlertgroupLabel'], cwd=path, check=True)

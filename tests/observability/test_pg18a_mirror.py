#!/usr/bin/env python3
"""Exercise the Fairy mirror VMRule with vmalert-tool (requires PyYAML)."""
from pathlib import Path
import subprocess
import sys
import tempfile

import yaml

ROOT = Path(__file__).resolve().parents[2]
RULE = ROOT / ('kubernetes/apps/observability/victoria-metrics/k8s-stack/helm/'
               'pg-18a-mirror/vmrule.yaml')
SPEC = yaml.safe_load(RULE.read_text())['spec']
RULE_DEF = SPEC['groups'][0]['rules'][0]
EPOCH = 946684800
LABELS = dict(cluster='fairy-k8s01', job='kube-state-metrics', namespace='db',
              cronjob='pg-18a-bucket-mirror')


def series(values, **overrides):
    labels = ','.join(f'{key}="{value}"' for key, value in (LABELS | overrides).items())
    return dict(series=f'kube_cronjob_status_last_successful_time{{{labels}}}', values=values)


def alert_checks(rule, checks):
    expected = [dict(exp_labels=rule['labels'], exp_annotations=rule['annotations'])]
    return [dict(eval_time=f'{seconds}s', alertname=rule['alert'],
                 exp_alerts=expected if firing else []) for seconds, firing in checks]


def case(name, inputs, checks, rule=RULE_DEF):
    return dict(name=name, interval='30s', input_series=inputs,
                alert_rule_test=alert_checks(rule, checks))


cases = [
    case('exact threshold and recovery',
         [series(f'{EPOCH}x91 {EPOCH + 2750}x2')],
         [(2670, False), (2700, False), (2730, True), (2760, False)]),
    case('no timestamp even with similarly named or remote CronJobs',
         [series(f'{EPOCH}x4', cronjob='pg-18a-bucket-mirror-other'),
          series(f'{EPOCH}x4', cluster='atlantis-k8s01'),
          series(f'{EPOCH}x4', namespace='other')], [(60, True)]),
    case('zero', [series('0x4')], [(60, True)]),
    case('no samples', [], [(60, True)]),
    case('missing scrapes without a stale marker', [series(f'{EPOCH} _x4')],
         [(30, False), (60, True), (90, True)]),
    case('stale marker', [series(f'{EPOCH} stale _x3')], [(30, True), (60, True)]),
    case('duplicate reporters, one valid', [series('0x4', instance='first'),
                                           series(f'{EPOCH}x4', instance='second')], [(60, False)]),
    case('future timestamp', [series(f'{EPOCH + 600}x4')], [(60, True)]),
]

low_rule, critical_rule, missing_rule = SPEC['groups'][1]['rules']
GIB = 1024 ** 3


def capacity(available, total, **overrides):
    labels = ','.join(f'{key}="{value}"' for key, value in (LABELS | overrides).items()
                      if key != 'job')
    return [dict(series=f'pg18a_mirror_mount_{kind}_bytes{{{labels}}}', values=values)
            for kind, values in [('available', available), ('total', total)]]


def transition(name, inputs, checks):
    test = case(name, inputs, [])
    for index, rule in enumerate((low_rule, critical_rule, missing_rule)):
        test['alert_rule_test'].extend(alert_checks(
            rule, [(seconds, states[index]) for seconds, *states in checks]))
    return test


cases += [
    case('warning waits ten minutes and clears at 256 GiB',
         capacity(f'{200 * GIB} _x20 {256 * GIB}', f'{2048 * GIB} _x20 {2048 * GIB}'),
         [(570, False), (600, True), (630, False)], low_rule),
    case('critical has no hold and 128 GiB is not critical',
         capacity(f'{128 * GIB} 0', f'{2048 * GIB}x1'),
         [(0, False), (30, True), (1830, False)], critical_rule),
    case('gap on startup or a lost publisher; the next pair clears it',
         capacity(f'_ {512 * GIB} _x60 {512 * GIB}', f'_ {2048 * GIB} _x60 {2048 * GIB}'),
         [(0, True), (30, False), (1800, False), (1830, True), (1860, False)], missing_rule),
    case('ignore another mirror, zero total and torn pairs',
         capacity('0 _ 0', f'0 {2048 * GIB} _')
         + capacity('0x3', f'{2048 * GIB}x3', cronjob='other-mirror'),
         [(0, True), (30, True), (60, True)], missing_rule),
    transition('zero, torn pair, then valid critical and healthy pairs',
               capacity(f'_ 0 _x21 {100 * GIB} {512 * GIB}',
                        f'_ {2048 * GIB} _x20 {2048 * GIB}x2'),
               [(60, False, True, False), (630, True, True, False),
                (660, False, False, True), (690, False, True, False),
                (720, False, False, False)]),
    transition('zero expires at 30 minutes and the next pair clears the gap',
               capacity(f'_ 0 _x60 {512 * GIB}', f'_ {2048 * GIB} _x60 {2048 * GIB}'),
               [(1800, True, True, False), (1830, False, False, True),
                (1860, False, False, False)]),
]

with tempfile.TemporaryDirectory(prefix='pg18a-mirror-alert-') as directory:
    path = Path(directory)
    (path / 'rules.yaml').write_text(yaml.safe_dump(SPEC))
    (path / 'tests.yaml').write_text(yaml.safe_dump(dict(rule_files=['rules.yaml'],
        evaluation_interval='30s', tests=cases)))
    subprocess.run([sys.argv[1] if len(sys.argv) > 1 else 'vmalert-tool',
                    'unittest', '-files', str(path / 'tests.yaml'), '-disableAlertgroupLabel'],
                   cwd=path, check=True)

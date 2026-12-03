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


def case(name, inputs, checks):
    expected = [dict(exp_labels=RULE_DEF['labels'], exp_annotations=RULE_DEF['annotations'])]
    return dict(name=name, interval='30s', input_series=inputs,
                alert_rule_test=[dict(eval_time=f'{seconds}s', alertname=RULE_DEF['alert'],
                                      exp_alerts=expected if firing else [])
                                 for seconds, firing in checks])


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

with tempfile.TemporaryDirectory(prefix='pg18a-mirror-alert-') as directory:
    path = Path(directory)
    (path / 'rules.yaml').write_text(yaml.safe_dump(SPEC))
    (path / 'tests.yaml').write_text(yaml.safe_dump(dict(rule_files=['rules.yaml'],
        evaluation_interval='30s', tests=cases)))
    subprocess.run([sys.argv[1] if len(sys.argv) > 1 else 'vmalert-tool',
                    'unittest', '-files', str(path / 'tests.yaml'), '-disableAlertgroupLabel'],
                   cwd=path, check=True)

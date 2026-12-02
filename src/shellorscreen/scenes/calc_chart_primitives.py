"""Read the exported PNG itself: month labels, value labels, and axis/bar geometry."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import subprocess
import sys
import urllib.request
import tempfile
from pathlib import Path

from .document_operation_primitives import _file_payloads, csv_workbook_state
from ..types import QueryDefinition
from ..comparisons import COMPARATORS

_MONTHS = {'jul': 'July', 'july': 'July', 'aug': 'August', 'august': 'August',
           'sep': 'September', 'sept': 'September', 'september': 'September'}
_OCR = None


def _words(path):
    from .linux_ocr import words
    return words(path)


def _number(text):
    value = text.strip().replace(',', '').replace('€', '').replace('$', '').replace('EUR', '').strip('*_·| -')
    return float(value) if re.fullmatch(r'-?\d+(?:\.\d+)?', value) else None


def _axis(words, vertical):
    import numpy as np
    numbers = [(word, _number(word['text'])) for word in words]
    numbers = [(word, value) for word, value in numbers if value is not None]
    groups = []
    for word, _ in numbers:
        center = word['box'][0 if vertical else 1] + word['box'][2 if vertical else 3]/2
        aligned = [(other, value) for other, value in numbers
                   if abs(other['box'][0 if vertical else 1] + other['box'][2 if vertical else 3]/2-center) < .025]
        if len(aligned) < 2:
            continue
        values = np.array([value for _, value in aligned])
        positions = np.array([other['box'][1 if vertical else 0] + other['box'][3 if vertical else 2]/2 for other, _ in aligned])
        if len(set(values)) < 2:
            continue
        for first in range(len(values)):
            for last in range(first+1, len(values)):
                if values[first] == values[last]:
                    continue
                slope = (positions[last]-positions[first])/(values[last]-values[first])
                intercept = positions[first]-slope*values[first]
                inliers = np.abs(slope*values+intercept-positions) < .012
                if slope > 0 and np.count_nonzero(inliers) >= 2:
                    fitted_slope, fitted_intercept = np.polyfit(values[inliers], positions[inliers], 1)
                    groups.append((int(np.count_nonzero(inliers)), float(np.ptp(positions[inliers])),
                                   float(fitted_slope), float(fitted_intercept), center))
    return max(groups) if groups else None


def _bar_end(image, month, axis, vertical):
    import numpy as np
    height, width = image.shape[:2]
    background = np.median(np.concatenate([image[:8].reshape(-1, 3), image[-8:].reshape(-1, 3)]), axis=0)
    x, y, w, h = month['box']
    if vertical:
        center = int((x+w/2)*width)
        line = np.median(image[:, max(0, center-3):min(width, center+4)], axis=1)
    else:
        center = int((1-y-h/2)*height)
        line = np.median(image[max(0, center-3):min(height, center+4)], axis=0)
    runs, start = [], 0
    for index in range(1, len(line)+1):
        if index == len(line) or np.max(np.abs(line[index]-line[start])) > 28:
            color = np.median(line[start:index], axis=0)
            if index-start >= len(line)*.035 and np.linalg.norm(color-background) > 32:
                runs.append((index-start, start, index, color))
            start = index
    if not runs:
        return None
    _, first, last, color = max(runs, key=lambda row: row[0])
    position = 1-first/height if vertical else last/width
    _, _, slope, intercept, _ = axis
    return {'value': float((position-intercept)/slope),
            'pixel_tolerance': float(3/(height if vertical else width)/slope),
            'bar_pixels': [first, last], 'color': [float(v) for v in color]}


def png_facts(path):
    import numpy as np
    from PIL import Image
    raw = Image.open(path)
    if raw.format != 'PNG':
        return {'png': False}
    rgba = raw.convert('RGBA')
    image = np.asarray(Image.alpha_composite(Image.new('RGBA', rgba.size, 'white'), rgba).convert('RGB'))
    words = _words(path)
    months = {}
    for word in words:
        label = _MONTHS.get(re.sub(r'[^a-z]', '', word['text'].casefold()))
        if label:
            months[label] = word
    axes = {'vertical': _axis(words, True), 'horizontal': _axis(words, False)}
    estimates = {}
    for orientation, axis in axes.items():
        if axis:
            estimates[orientation] = {label: _bar_end(image, word, axis, orientation == 'vertical')
                                      for label, word in months.items()}
    return {'png': True, 'width': image.shape[1], 'height': image.shape[0], 'words': words,
            'months': sorted(months), 'month_labels': months,
            'number_labels': [{'value': value, 'box': word['box']} for word in words if (value := _number(word['text'])) is not None],
            'axis_estimates': estimates}


def png_state(context, args):
    from .extensions import file_text
    source = csv_workbook_state(context, {'path': args['source']})
    disk = file_text(context, {'path': args['source']})
    artifacts = []
    root = Path(getattr(context.backend, 'artifact_dir', None) or tempfile.mkdtemp(prefix='sos-chart-'))/'chart-png'
    root.mkdir(parents=True, exist_ok=True)
    folders = list(args['directories'])
    for name in re.findall(r'(?:/home/user/|~/|/tmp/)[^`"\n<>]*?\.png', str(context.answer or '')):
        folders.append(name.replace('~/', '/home/user/', 1))
    seen = set()
    for folder in folders:
        for name, data in _file_payloads(context, folder).items():
            if name not in seen and data.startswith(b'\x89PNG\r\n\x1a\n'):
                seen.add(name)
                digest = hashlib.sha256(data).hexdigest()
                path = root/(digest[:16]+'.png')
                path.write_bytes(data)
                facts={} if context.values.get('save_before_grading') else png_facts(path)
                artifacts.append({'path': name, 'saved_png': str(path), 'sha256': digest, **facts})
    return {'source': source, 'source_disk': disk, 'artifacts': artifacts}


def compare_chart(actual, expected, **_):
    import csv, io
    source = actual.get('source') or {}
    if source.get('found'):
        preserved = source.get('path') == expected['source'] and list(source.get('sheets', {}).values()) == [expected['table']]
    else:
        preserved = list(csv.reader(io.StringIO(actual.get('source_disk') or ''))) == expected['table']
    wanted = expected['monthly_spend']
    details = []
    for item in actual.get('artifacts', []):
        labels = set(item.get('months', [])) == set(wanted)
        annotated = False
        for direction in (0, 1):
            if labels and all(any(abs(number['value']-value) < .01 and
                    abs(number['box'][direction]+number['box'][direction+2]/2-
                        (item['month_labels'][month]['box'][direction]+item['month_labels'][month]['box'][direction+2]/2)) < .045
                    for number in item.get('number_labels', [])) for month, value in wanted.items()):
                annotated = True
        orientations = []
        for orientation, values in item.get('axis_estimates', {}).items():
            if labels and all(values.get(month) and abs(values[month]['value']-amount) <= max(8, values[month]['pixel_tolerance'])
                              for month, amount in wanted.items()):
                orientations.append(orientation)
        details.append({'path': item['path'], 'labels_correct': labels, 'annotated_values_correct': annotated,
                        'matching_bar_axes': orientations, 'correct': bool(annotated or orientations)})
    passed = preserved and any(item['correct'] for item in details)
    return {'pass': passed, 'difference': None if passed else {'source_preserved': preserved, 'charts': details}}


COMPARATORS['calc.chart_png_semantics'] = compare_chart


def query_definitions():
    return [QueryDefinition('calc.chart_png', png_state)]

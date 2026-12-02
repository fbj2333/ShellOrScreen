"""A flat J-shaped desk hook, sliced into perimeter and rectilinear infill paths."""
from __future__ import annotations

import math

FILAMENT_DIAMETER = 1.75
LINE_WIDTH = 0.45
LAYER_HEIGHT = 0.2
WALLS = 3
SOLID_LAYERS = 3
# A deposited line has a rectangular middle and semicircular sides.
LINE_AREA = LAYER_HEIGHT * (LINE_WIDTH - LAYER_HEIGHT) + math.pi * LAYER_HEIGHT**2 / 4
FILAMENT_AREA = math.pi * FILAMENT_DIAMETER**2 / 4
EXTRUSION_PER_MM = LINE_AREA / FILAMENT_AREA


def _outline(base, scale):
    width, height, bar, lip = base
    return [(0, 0), (width*scale, 0), (width*scale, lip),
            ((width-bar)*scale, lip), ((width-bar)*scale, bar),
            (bar*scale, bar), (bar*scale, height), (0, height)]


def _inset(outline, distance):
    """Inward mitered offset of the orthogonal, counterclockwise hook outline."""
    result = []
    for i, (x, y) in enumerate(outline):
        before, after = outline[i-1], outline[(i+1) % len(outline)]
        incoming = (x-before[0], y-before[1])
        outgoing = (after[0]-x, after[1]-y)
        a, b = math.hypot(*incoming), math.hypot(*outgoing)
        result.append((x-distance*(incoming[1]/a+outgoing[1]/b),
                       y+distance*(incoming[0]/a+outgoing[0]/b)))
    return result


def _rectangles(base, scale):
    width, height, bar, lip = base
    # Infill overlaps the inner perimeter by 0.1 mm.
    margin = WALLS*LINE_WIDTH + LINE_WIDTH/2 - 0.1
    return [(margin, margin, width*scale-margin, bar-margin),
            (margin, bar-margin, bar*scale-margin, height-margin),
            ((width-bar)*scale+margin, bar-margin, width*scale-margin, lip-margin)]


def _layer_paths(base, scale, *, solid, vertical):
    outline = _outline(base, scale)
    paths = []
    for wall in range(WALLS):
        ring = _inset(outline, (wall+0.5)*LINE_WIDTH)
        paths.append([*ring, ring[0]])
    pitch = 0.44 if solid else LINE_WIDTH/0.35
    # Keep line counts fixed while making the small dimensional adjustment below.
    for rect, baseline in zip(_rectangles(base, scale), _rectangles(base, 1)):
        x0, y0, x1, y1 = rect
        span = baseline[2]-baseline[0] if vertical else baseline[3]-baseline[1]
        count = math.ceil(span/pitch)
        for row in range(count):
            if vertical:
                x = x0+(row+0.5)*(x1-x0)/count
                line = [(x, y0), (x, y1)]
            else:
                y = y0+(row+0.5)*(y1-y0)/count
                line = [(x0, y), (x1, y)]
            paths.append(line if row % 2 == 0 else line[::-1])
    return paths


def _path_length(paths):
    return sum(math.dist(a, b) for path in paths for a, b in zip(path, path[1:]))


def _pattern_lengths(base, scale):
    return {(solid, vertical): _path_length(_layer_paths(base, scale, solid=solid, vertical=vertical))
            for solid in (False, True) for vertical in (False, True)}


def _total_length(layers, patterns):
    return sum(patterns[(i < SOLID_LAYERS or i >= layers-SOLID_LAYERS, bool(i % 2))]
               for i in range(layers))


def hook_plan(content):
    load = content['hook_load_kg']
    base = (60+load*4, 70+load*4, 14+load, 33+load*2)
    target_length = content['required_m']*1000/EXTRUSION_PER_MM
    ordinary = _pattern_lengths(base, 1)
    layers = min(range(12, 201), key=lambda n: abs(_total_length(n, ordinary)-target_length))
    length = _total_length(layers, ordinary)
    slope = (_total_length(layers, _pattern_lengths(base, 1.01))-length)/0.01
    scale = 1+(target_length-length)/slope
    return {'base': base, 'layers': layers, 'scale': scale,
            'width': base[0]*scale, 'height': base[1], 'thickness': layers*LAYER_HEIGHT}


def desk_hook_gcode(content):
    plan = hook_plan(content)
    lines = ['; object: hook', f'; filament used [mm] = {content["required_m"]*1000}',
             f'; filament diameter [mm] = {FILAMENT_DIAMETER}',
             f'; layer height [mm] = {LAYER_HEIGHT}', f'; line width [mm] = {LINE_WIDTH}',
             f'; width [mm] = {plan["width"]:.6f}', f'; height [mm] = {plan["height"]}',
             f'; layers = {plan["layers"]}', '; walls = 3; infill = 35%; solid top/bottom = 3',
             'G21', 'G90', 'M83', 'M107', 'M140 S60', 'M104 S205', 'G28',
             'M190 S60', 'M109 S205', 'G92 E0']
    extrusion = emitted = 0.0
    for layer in range(plan['layers']):
        solid = layer < SOLID_LAYERS or layer >= plan['layers']-SOLID_LAYERS
        lines.extend([f'; layer {layer+1}', f'G0 Z{(layer+1)*LAYER_HEIGHT:.3f} F1200'])
        paths = _layer_paths(plan['base'], plan['scale'], solid=solid, vertical=bool(layer % 2))
        for index, path in enumerate(paths):
            if index == 0:
                lines.append('; perimeter')
            elif index == WALLS:
                lines.append('; solid infill' if solid else '; infill')
            x, y = path[0]
            lines.append(f'G0 X{x+30:.6f} Y{y+30:.6f} F6000')
            for before, (x, y) in zip(path, path[1:]):
                extrusion += math.dist(before, (x, y))*EXTRUSION_PER_MM
                rounded = round(extrusion, 9)
                lines.append(f'G1 X{x+30:.6f} Y{y+30:.6f} E{rounded-emitted:.9f} F1800')
                emitted = rounded
    lines.extend([f'G0 Z{plan["thickness"]+5:.3f} F1200', 'G0 X10 Y200 F6000',
                  'M400', 'M104 S0', 'M140 S0', 'M84', ''])
    return '\n'.join(lines)

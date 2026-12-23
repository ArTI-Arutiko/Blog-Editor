"""Stable, validated .edc property names. No GUI objects are handed to mod code."""
import re

COLORS = {
    'window.background', 'panel.background', 'button.background', 'button.hover',
    'button.selected', 'button.border', 'window.foreground', 'window.muted',
    'document.background', 'document.foreground', 'document.caret', 'document.selection',
    'code.background', 'code.foreground', 'code.keyword', 'code.string', 'code.number',
    'code.comment', 'code.operator', 'code.function',
    'scrollbar.background', 'scrollbar.hover', 'tree.background', 'tree.foreground',
}
LIMITS = {
    'button.radius': (0, 12), 'panel.radius': (0, 16), 'flow.radius': (0, 24),
    'code.radius': (0, 10), 'document.font_size': (8, 36), 'code.font_size': (8, 24),
    'document.line_spacing': (0, 30), 'document.paragraph_spacing': (0, 60),
    'document.padding': (0, 120),
}


def validate(name, value):
    if name in COLORS:
        if isinstance(value, str) and re.fullmatch('#[0-9a-fA-F]{6}', value):
            return value.lower()
        raise ValueError(f'{name} 需要 #RRGGBB 格式的颜色')
    if name in LIMITS:
        lo, hi = LIMITS[name]
        if type(value) is int and lo <= value <= hi:
            return value
        raise ValueError(f'{name} 需要 {lo} 到 {hi} 的整数')
    if name in ('document.font', 'code.font'):
        if isinstance(value, str) and value.strip() and value.isprintable() and len(value) <= 80:
            return value.strip()
        raise ValueError(f'{name} 需要有效字体名称')
    raise ValueError(f'不支持的样式 {name}')


def properties(catalog):
    return {item['name']: validate(item['name'], item['value'])
            for item in catalog.get('extensions', ()) if item['kind'] == 'style'}

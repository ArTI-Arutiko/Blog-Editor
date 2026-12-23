"""Select active features without deleting any provider or executing mod code."""

GROUPS = ('tasks', 'hooks', 'extensions')


def key_for(item):
    """A stable key for a selectable feature, independent of its display label."""
    if 'kind' in item:
        kind = item['kind']
        if kind in ('preview', 'frontmatter', 'markdown'):
            return kind
        if kind == 'template':
            kind = 'command'
        key = f"{kind}:{item['name']}"
        return key + ':' + item['owner'] if kind == 'event' else key
    mode = item.get('mode', 'task')
    key = f"{mode}:{item['path']}"
    return key + ':' + item['owner'] if mode in ('before', 'after') else key


def _can_target(hook, owner, targets, requires):
    """When a task has several providers, don't silently redirect another provider's hooks."""
    source = hook['owner']
    if source in targets:
        return owner == source
    return owner in requires.get(source, {})


def _validate(registry, requires):
    depths, targets = {}, {}
    for item in registry['tasks']:
        path, owner = item['path'], item['owner']
        parts = path.split('/')
        group, depth = depths.setdefault(parts[0], (owner, len(parts)))
        if depth != len(parts):
            raise ValueError(f'菜单层级冲突 {parts[0]}：{group} 与 {owner}')
        targets.setdefault(path, []).append(owner)
    seen = set()
    for hook in registry['hooks']:
        path, owner, mode = hook['path'], hook['owner'], hook['mode']
        if path not in targets:
            raise ValueError(f'{owner} 找不到钩子目标 {path}')
        if not any(_can_target(hook, mid, targets[path], requires) for mid in targets[path]):
            target = ' 或 '.join(targets[path])
            raise ValueError(f'{owner} 的 {mode} 钩子指向 {target} 的操作「{path}」，'
                             f'请在 {owner} 的 manifest.json 中将 {target} 声明为直接依赖')
        if mode == 'replace':
            if (owner, path) in seen:
                raise ValueError(f'{owner} 重复替换同一操作 {path}')
            seen.add((owner, path))


def resolve(registry, requires, *, choices=None, disabled=(), order=None):
    """Apply preferences atomically. The registry always contains disabled alternatives too."""
    _validate(registry, requires)
    order = list(requires if order is None else order)
    if len(order) != len(requires) or set(order) != set(requires):
        raise ValueError('模组优先顺序必须包含所有已安装的 ID，且不重复')
    position = {mid: i for i, mid in enumerate(order)}
    disabled = set(disabled)
    if disabled - requires.keys():
        raise ValueError('禁用列表中包含未安装模组')
    inactive = disabled.copy()
    # User order and dependency order are independent.
    while True:
        blocked = {mid for mid, deps in requires.items() if inactive.intersection(deps)}
        if blocked <= inactive:
            break
        inactive.update(blocked)

    providers = {}
    for group in GROUPS:
        for item in registry[group]:
            owners = providers.setdefault(key_for(item), [])
            if item['owner'] not in owners:
                owners.append(item['owner'])
    for owners in providers.values():
        owners.sort(key=position.__getitem__)
    choices = dict(choices or {})
    for key, owner in choices.items():
        if key not in providers or (owner != '' and owner not in providers[key]):
            raise ValueError(f'无效的模组功能选择 {key} → {owner}')

    selected = {}
    for key, owners in providers.items():
        available = [mid for mid in owners if mid not in inactive]
        selected[key] = _choose(choices, key, available)

    # A hook may only run for the winning task provider it explicitly depends on.
    eligible = {}
    for hook in registry['hooks']:
        key = key_for(hook)
        owners = eligible.setdefault(key, set())
        task_key = 'task:' + hook['path']
        target = selected[task_key]
        if target and _can_target(hook, target, providers[task_key], requires):
            owners.add(hook['owner'])
    for key, owners in eligible.items():
        available = [mid for mid in providers[key] if mid in owners and mid not in inactive]
        selected[key] = _choose(choices, key, available)

    active = {}
    for group in GROUPS:
        active[group] = [item for item in registry[group] if selected[key_for(item)] == item['owner']]
    # Keep menu order independent of priority order. Reorder only chained callbacks.
    active['hooks'].sort(key=lambda h: position[h['owner']])
    active['extensions'].sort(key=lambda e: position[e['owner']])
    return dict(**active, registry=registry, providers=providers, choices=choices,
                disabled=[mid for mid in order if mid in disabled],
                inactive=[mid for mid in order if mid in inactive], order=order, selected=selected)


def _choose(choices, key, available):
    preferred = choices.get(key)
    if preferred == '' or preferred in available:
        return preferred
    return available[0] if available else ''


def management(catalog, ids):
    """Legacy EFT snapshots had only tasks and hooks. Recover their implicit dependencies."""
    if 'registry' in catalog:
        return catalog
    registry = {key: catalog.get(key, []) for key in GROUPS}
    requires = {mid: set() for mid in ids}
    owners = {task['path']: task['owner'] for task in registry['tasks']}
    for hook in registry['hooks']:
        if hook['path'] in owners:
            requires[hook['owner']].add(owners[hook['path']])
    return resolve(registry, requires)


def inherit(registry, requires, previous, retained):
    """Preserve user decisions across additions/removals, including previously disabled choices."""
    ids = requires.keys()
    prior = [mid for mid in previous.get('order', retained) if mid in ids]
    order = prior + [mid for mid in requires if mid not in prior]
    disabled = [mid for mid in previous.get('disabled', ()) if mid in ids]
    choices = {}
    for group in GROUPS:
        for item in registry[group]:
            key = key_for(item)
            owner = previous.get('choices', {}).get(key)
            if owner in ('', item['owner']):
                choices[key] = owner
    return resolve(registry, requires, choices=choices, disabled=disabled, order=order)

"""迁移已经提取为 HTML 引用的本地图片；不重新下载或重新编号。"""
import html
from pathlib import Path
import re
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from .core import contained_path, read, split_document
from .formatting import document

IMG = re.compile(r'<img\b[^>]*>', re.I)
SRC = re.compile(r'(?<![\w:-])(src\s*=\s*)([\'"])(.*?)\2', re.I | re.S)


def references(text, public):
    base = split_document(text)[0].get("imageDir", "")
    result = []
    for tag in IMG.finditer(text):
        match = SRC.search(tag[0])
        if not match:
            continue
        url = urlsplit(html.unescape(match[3]))
        path = url.path if url.path.startswith('/') else base.rstrip('/') + '/' + url.path
        if url.scheme or url.netloc or not path.startswith('/Picture/'):
            continue
        try:
            file = contained_path(public, unquote(path).lstrip('/'))
        except ValueError:
            continue
        start = tag.start() + match.start(3)
        end = tag.start() + match.end(3)
        result.append((start, end, file, url))
    return result


def shared_images(ctx, article, files):
    """保守检查其他源文件；读取失败则保留所有旧图，不冒险删除。"""
    public = ctx.project / 'public'
    urls = {file: '/' + file.relative_to(public).as_posix() for file in files}
    candidates = set()
    pending = [ctx.project / 'src', ctx.prepare, ctx.articles]
    visited = set()
    try:
        while pending:
            ctx.check()
            directory = pending.pop()
            if directory in visited or directory.is_symlink() or directory.is_junction() or not directory.is_dir():
                continue
            visited.add(directory)
            for file in directory.iterdir():
                if file.name.casefold() in ('.git', 'node_modules', '_editor_backups'):
                    continue
                if file.is_symlink() or file.is_junction():
                    continue
                if file.is_dir():
                    pending.append(file)
                elif file.suffix.lower() in ('.md', '.mdx', '.astro', '.html', '.json', '.css', '.ts', '.js') and file.is_file():
                    candidates.add(file)
    except OSError as error:
        ctx.log('警告', f'无法检查图片引用，本次保留旧图片：{error}')
        return set(files)
    shared = set()
    for file in candidates:
        ctx.check()
        if file == article.resolve():
            continue
        try:
            text = unquote(html.unescape(read(file)))
        except (OSError, UnicodeError):
            ctx.log('警告', f'无法检查 {file.name}，本次保留旧图片')
            return set(files)
        for image, url in urls.items():
            if url in text or ('imageDir:' in text and image.name in text):
                shared.add(image)
    return shared


def migrate(ctx, article):
    original = read(article)
    public = (ctx.project / 'public').resolve()
    found = references(original, public)
    if not found:
        ctx.log('跳过', '未发现 /Picture/ 开头的 HTML 图片引用')
        return
    ctx.log('信息', f'发现 {len(found)} 处本地图片引用')
    root = public / 'Picture' / ('WpCTF' if ctx.collection == 'CTF' else 'WpDF')
    prefix = root.relative_to(ctx.project).as_posix() + '/'
    source = ctx.ask_directory(f'原图片目录：{prefix} 下的相对路径；回车跳过本文', root)
    if source is None:
        return
    if not source.is_dir():
        raise ValueError('原图片目录不存在')
    target = ctx.ask_directory(f'目标图片目录：{prefix} 下的相对路径；回车跳过本文', root)
    if target is None:
        return
    if source == target:
        ctx.log('跳过', '原目录与目标目录相同')
        return
    selected = [item for item in found if item[2].is_relative_to(source)]
    if not selected:
        ctx.log('跳过', '本文没有引用原目录中的图片')
        return

    # 所有冲突和缺失检查都在写入之前完成，不覆盖不同内容的目标文件。
    plan = {}
    for _, _, old, _ in selected:
        if old in plan:
            continue
        if not old.is_file():
            raise ValueError('找不到原图片：' + str(old))
        destination = contained_path(target, old.relative_to(source).as_posix())
        data = old.read_bytes()
        if destination.exists() and (not destination.is_file() or destination.read_bytes() != data):
            raise ValueError(f'目标存在不同内容的同名文件，未迁移：{destination}')
        plan[old] = (destination, data)

    shared = shared_images(ctx, article, plan)
    for old, (destination, data) in plan.items():
        if old != destination:
            ctx.write(destination, data)

    metadata, _, _ = split_document(original)
    base = metadata.get('imageDir')
    update_base = base and contained_path(public, unquote(base).lstrip('/')) == source
    replacements = []
    for start, end, old, url in selected:
        destination = plan[old][0]
        new_path = '/' + '/'.join(quote(part, safe='') for part in destination.relative_to(public).parts)
        if update_base and destination.parent == target:
            new_path = quote(destination.name, safe='')
        href = urlunsplit(('', '', new_path, url.query, url.fragment))
        replacements.append((start, end, html.escape(href, quote=True)))
    updated = original
    for start, end, value in reversed(replacements):
        updated = updated[:start] + value + updated[end:]
    if update_base:
        metadata['imageDir'] = '/' + target.relative_to(public).as_posix()
        updated = document(metadata, split_document(updated)[2], original)
    ctx.write(article, updated)

    # 新文件与文章均写入成功后才删除旧图；共享图片和作为新目标的图片保留。
    destinations = {destination for destination, _ in plan.values()}
    moved = 0
    for old, (_, data) in plan.items():
        ctx.check()
        if old in shared or old in destinations:
            ctx.log('保留', f'旧图片仍被引用或作为迁移目标：{ctx.display_path(old)}')
            continue
        # 删除前重新验证，避免误删已被别的程序改动的文件。
        if old.read_bytes() != data:
            ctx.log('警告', '原图片已改变，保留：' + ctx.display_path(old))
            continue
        if ctx.backup and old not in ctx.saved:
            backup = ctx.backup_root / old.relative_to(ctx.project)
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_bytes(data)
            ctx.saved.add(old)
        old.unlink()
        moved += 1
        ctx.log('成功', '已移除旧图片：' + ctx.display_path(old))
    ctx.log('信息', f'已更新 {len(selected)} 处引用；迁移 {len(plan)} 张图片；删除旧文件 {moved} 个')

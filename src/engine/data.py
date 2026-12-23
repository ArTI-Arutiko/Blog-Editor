import json
import re
from bs4 import BeautifulSoup, Comment, NavigableString, Tag
import markdown
from markdown.extensions.fenced_code import FencedCodeExtension
from markdown.treeprocessors import Treeprocessor
from .core import markdown_files, normalized_path, read, split_document


def questions(body):
    result = []

    class Capture(Treeprocessor):
        def run(self, root):
            for element in root.iter():
                if element.tag in ('h2', 'h3', 'h4', 'h5', 'h6'):
                    text = ''.join(element.itertext())
                    text = BeautifulSoup(text, 'html.parser').get_text().strip()
                    if text:
                        result.append((int(element.tag[1]), text))
            return root

    parser = markdown.Markdown(extensions=[FencedCodeExtension()])
    parser.treeprocessors.register(Capture(parser), 'capture_questions', 0)
    parser.convert(body)
    if not result:
        return None
    depth = min(d for d, _ in result)
    return [text for d, text in result if d == depth]


def article_data(ctx, collection, mode='both'):
    root = ctx.collection_root(collection)
    if not root.exists():
        raise ValueError(f'{collection} 集合目录不存在，保留旧数据：{root}')
    tree, cache = [], {}
    for file in markdown_files(root):
        ctx.check()
        ctx.log('文件', ctx.display_path(file))
        relative = file.relative_to(root).as_posix()
        try:
            data, _, body = split_document(read(file))
        except Exception as error:
            ctx.errors += 1
            ctx.log('错误', f'{relative}：元数据解析失败，停止该集合输出，保留旧 data · {error}')
            return
        heading_list = questions(body)
        if heading_list:
            cache[normalized_path(relative)] = heading_list
        if data.get('status') == 'draft':
            ctx.log('跳过', f'{relative}：草稿不录入目录')
            continue
        level = tree
        for folder in file.relative_to(root).parts[:-1]:
            node = next((n for n in level if n['key'] == folder and n['children'] is not None), None)
            if node is None:
                node = dict(key=folder, href=None, data=None, children=[])
                level.append(node)
            level = node['children']
        fields = {key: data[key] for key in ('title', 'pubDate', 'tags', 'type', 'status') if key in data}
        level.append(dict(key=file.stem, href=f'/wps/{collection}/{normalized_path(relative)}', data=fields, children=None))

    def sort(nodes):
        nodes.sort(key=lambda node: (node['children'] is None, node['key'].casefold()))
        for node in nodes:
            if node['children'] is not None:
                sort(node['children'])
    sort(tree)
    outputs = (ctx.project / 'src/data/Content/WPs' / collection, ctx.project / 'public/data' / collection)

    # 按真实集合完整重建，删除已移动、删除或被下划线规则排除的旧记录。
    for output in outputs:
        if mode in ('both', 'catalog'):
            ctx.write_json(output / 'catalog.json', tree)
        if mode in ('both', 'questions'):
            ctx.write_json(output / 'questions.json', cache)


def parse_board(source):
    _, _, body = split_document(source)
    root = BeautifulSoup(body, 'html.parser')

    def children(element):
        blocks = []
        for child in element.children:
            if isinstance(child, Comment):
                continue
            if isinstance(child, NavigableString):
                if str(child).strip():
                    blocks.append(dict(type='text', text=str(child)))
                continue
            if not isinstance(child, Tag):
                continue
            tag = child.name.lower()
            if re.fullmatch('h[1-6]', tag):
                block = dict(type='title', level=int(tag[1]), text=child.get_text())
            elif tag == 'p':
                block = dict(type='paragraph', children=children(child))
            elif tag == 'img':
                block = dict(type='image', src=child.get('src', ''))
                if child.get('alt'):
                    block['alt'] = child['alt']
            elif tag == 'a':
                block = dict(type='link', text=child.get_text(), href=child.get('href', ''))
            else:
                block = dict(type='other', text=child.get_text())
            blocks.append(block)
        return blocks
    return children(root)


def board_data(ctx):
    directory = ctx.prepare
    destination = ctx.project / 'src/data/InfBoard/contacts.json'
    if not directory.exists():
        ctx.log('跳过', '输入 _Prepare 目录不存在')
        return
    result = json.loads(read(destination)) if destination.exists() else {}
    if not isinstance(result, dict):
        raise ValueError('旧 contacts.json 不是对象；为避免丢失数据，本次不覆盖')
    for file in sorted(directory.iterdir()):
        ctx.check()
        if file.is_file() and not file.is_symlink() and file.suffix.lower() in ('.astro', '.html') and file.stem.isascii() and file.stem.isdigit():
            ctx.log('文件', file.name)
            result[file.stem] = parse_board(read(file))
    ctx.write_json(destination, result)

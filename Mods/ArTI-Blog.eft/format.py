"""Select, order or move the existing blog actions here."""


def register(editor):
    wp = editor.category('格式化文档').page('WP')
    wp.native('process').native('extract-base64').native('migrate-images')
    batch = editor.category('批量处理数据').page('WP')
    batch.native('data').native('publish')
    repair = editor.category('修复文档')
    repair.native('svg').native('quotes').native('test')

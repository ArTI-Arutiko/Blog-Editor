"""Integration check shipped with the application for --gui-self-test."""
import json
from pathlib import Path
import sys
from tkinter import messagebox, simpledialog, ttk

from tkinterdnd2 import COPY, REFUSE_DROP

from editor_settings import EditorSettings
from editor_theme import BG
from engine.core import AttachmentPrompt, BACK, read, split_document
from engine.tasks import CATEGORIES

UI_TASKS = {
    '格式化文档': ('处理文章（图片、元数据、附件）', '提取 Base64 文件', '迁移图片'),
    '批量处理数据': ('生成数据（目录、题目、信息板）', '发布'),
    '修复文档': CATEGORIES['修复文档'],
}


def check_new_article(app, content, press):
    """Use the actual hotkeys, tab and form. Only substitute the native path chooser."""
    import document_save
    from tkinter import filedialog

    ctf, note = content / 'CTF/Crypto.md', content / 'Knw/example.md'
    ctf.parent.mkdir()
    note.parent.mkdir()
    original_dialog, original_review = filedialog.asksaveasfilename, document_save.review
    choices = iter(('', str(ctf), str(ctf), str(note)))
    filedialog.asksaveasfilename = lambda **kw: next(choices)
    confirmations = iter((False, True, True))
    errors = []

    def review(*args, **kwargs):
        window = original_review(*args, **kwargs)
        window.geometry('+10000+10000')
        def submit():
            try:
                box = window.winfo_children()[0]
                cancel, confirm = box.winfo_children()[1].winfo_children()
                if not next(confirmations):
                    cancel.invoke()
                    return
                if 'Knw/' in window.title():
                    assert confirm.instate(['disabled'])
                    cards = box.winfo_children()[2].winfo_children()[0].winfo_children()
                    cards[-1].winfo_children()[-1].insert(0, '测试科目')
                assert confirm.instate(['!disabled'])
                confirm.invoke()
            except Exception as exc:
                errors.append(exc)
                window.destroy()
        window.after(20, submit)
        return window

    document_save.review = review
    try:
        press(app, '<Control-n>')
        t, slot = app.body_editor, app.document_path
        assert app.writing.untitled and app.grab_current() is None
        assert app.save_as_button.winfo_ismapped() and app.save_button.winfo_ismapped()
        t.insert('end-1c', '未命名正文')
        assert app.writing.save_draft() and not slot.exists()
        assert slot in document_save.pending_drafts(content)
        press(t, '<Control-s>')
        assert app.writing.untitled and not ctf.exists() and t.edit_modified()
        app.save_button.invoke()
        assert app.writing.untitled and not ctf.exists() and t.edit_modified()
        press(t, '<Control-s>')
        assert not errors, errors
        assert app.document_path == app.writing.path == app.desk.active == ctf
        assert slot not in app.desk.pages and not document_save.pending_drafts(content)
        assert split_document(read(ctf))[0]['type'] == 'Crypto'
        assert split_document(read(ctf))[2] == '未命名正文'
        t.insert('end-1c', ' · 副本')
        press(t, '<Control-Shift-s>')
        assert not errors, errors
        assert app.document_path == app.writing.path == app.desk.active == note
        assert split_document(read(note))[0]['subject'] == '测试科目'
        assert 'type' not in split_document(read(note))[0]
        assert '副本' in read(note) and '副本' not in read(ctf)
        t.insert('end-1c', ' · 再次保存')
        assert app.desk.book.tab(app.desk.pages[note], 'text').startswith('●')
        press(t, '<Control-s>')
        assert '再次保存' in read(note) and not t.edit_modified()
        press(t, '<Control-n>')
        assert app.writing.untitled and len(app.desk.pages) == 2
        draft = app.document_path
        app.body_editor.insert('1.0', '独立草稿')
        ask = messagebox.askyesnocancel
        try:
            messagebox.askyesnocancel = lambda *args, **kwargs: False
            app.desk.close()
        finally:
            messagebox.askyesnocancel = ask
        assert app.body_editor is t and app.document_path == note
        assert draft in document_save.pending_drafts(content)
        app.new_document(draft)
        assert app.body_editor.get('1.0', 'end-1c') == '独立草稿'
        assert app.body_editor.edit_modified() and not draft.exists()
        app.body_editor.edit_modified(False)
        app.desk.close()
        keys = {**app.shortcut_keys, '新建文章': 'F8', '另存为': 'F9'}
        app.store_shortcuts(keys, app.blacklist)
        press(t, '<F8>')
        assert app.writing.untitled
        assert 'F9' in app.save_as_button.cget('text')
        called = []
        filedialog.asksaveasfilename = lambda **kw: called.append(kw) or ''
        press(app.body_editor, '<F9>')
        assert len(called) == 1
        app.store_shortcuts({**keys, '新建文章': 'Ctrl+N', '另存为': 'Ctrl+Shift+S'}, app.blacklist)
        app.show_categories()
        app.update()
        assert app.page == 'categories'
    finally:
        filedialog.asksaveasfilename, document_save.review = original_dialog, original_review


def check_app_name(app):
    """Renaming works even before a blog is selected."""
    def controls():
        app.settings_button.invoke()
        app.update()
        dialog = app.grab_current()
        assert dialog.title() == app.app_name + ' 设置'

        def children(root):
            for widget in root.winfo_children():
                yield widget
                yield from children(widget)
        buttons = {b.cget('text'): b for b in children(dialog) if isinstance(b, ttk.Button)}
        name = next(w for w in children(buttons['恢复默认'].master) if isinstance(w, ttk.Entry))
        assert buttons['保存'].winfo_ismapped()
        return name, buttons

    assert app.title() == 'Editor'
    name, buttons = controls()
    name.delete(0, 'end')
    name.insert(0, '  同学笔记  ')
    buttons['保存'].invoke()
    assert app.title() == '同学笔记' and app.settings_button.cget('text') == '同学笔记 设置'
    assert EditorSettings(app.settings.home).app_name == '同学笔记'
    assert 'project' not in app.settings.data
    name, buttons = controls()
    buttons['恢复默认'].invoke()
    assert name.get() == 'Editor'
    buttons['取消'].invoke()
    assert app.title() == '同学笔记'
    name, buttons = controls()
    name.delete(0, 'end')
    buttons['保存'].invoke()
    assert app.title() == 'Editor' and EditorSettings(app.settings.home).app_name == 'Editor'


def check_empty_menu(app):
    assert not app.mods.menu and app.mods.current is None
    assert not app.navigation_buttons and not app.task_buttons and not app.task.get()
    assert not app.breadcrumb.get()
    assert not app.mod_panel.pack_slaves()
    assert not app.mod_panel.pack_propagate()
    assert ttk.Style(app).lookup(app.mod_panel.cget('style'), 'background') != BG
    assert not app.navigation.winfo_manager()
    assert app.editor_switch.winfo_exists()
    app.choose_category('格式化文档')
    app.choose_region('WP')
    app.start()
    assert app.page == 'categories' and not app.busy and app.category is None


def install_test_preset(store):
    """Install a fixture in the test's temporary home, independent of the user's Mods."""
    from mod_dialogs import _create
    from mod_store import update_hashes
    from mod_worker import trial

    folder = _create(store.mods, 'arti.blog')
    (folder / 'format.py').write_text("""def register(editor):
    editor.category('格式化文档').page('WP').native('process').native('extract-base64').native('migrate-images')
    editor.category('批量处理数据').page('WP').native('data').native('publish')
    editor.category('修复文档').native('svg').native('quotes').native('test')
""", encoding='utf8')
    update_hashes(folder)
    store.add(['arti.blog'], trial, lambda info: info['id'] == 'arti.blog')


def check_header(app):
    """All four actions, settings and both remapping buttons must fit."""
    app.update()
    heading = app.mode_heading
    widgets = [*app.home_controls, app.settings_button, app.blacklist_button]
    boxes = []
    for widget in widgets:
        assert widget.winfo_ismapped(), widget
        x = widget.winfo_rootx() - heading.winfo_rootx()
        y = widget.winfo_rooty() - heading.winfo_rooty()
        w, h = widget.winfo_width(), widget.winfo_height()
        rect = (x, y, x+w, y+h)
        assert w >= widget.winfo_reqwidth() and h >= widget.winfo_reqheight(), (widget, rect)
        assert 0 <= x and x+w <= heading.winfo_width(), (widget, rect, heading.winfo_width())
        assert 0 <= y and y+h <= heading.winfo_height(), (widget, rect, heading.winfo_height())
        for a, b, c, d in boxes:
            assert x+w <= a or x >= c or y+h <= b or y >= d, (rect, boxes)
        boxes.append(rect)


def check_mod_switching(app):
    """Catch transient unmapping as well as a different position after a switch."""
    app.update()
    panel, tree = app.mod_panel, app.directory_tree
    root = tree.get_children()[0]
    tree.item(root, open=True)
    tree.selection_set(root)
    tree.focus(root)
    app.update()
    static = (app.home_heading, *app.home_controls, app.settings_button, app.blacklist_button,
              panel, tree, *panel.categories.buttons.values())
    def positions():
        return [(w.winfo_rootx(), w.winfo_rooty(), w.winfo_width(), w.winfo_height()) for w in static]

    before, split = positions(), app.panes.sashpos(0)
    changes = []
    bindings = [(w, event, w.bind(event, lambda e: changes.append((str(e.widget), e.type)), add='+'))
                for w in static for event in ('<Unmap>', '<Destroy>', '<Configure>')]

    def stable():
        app.update()
        assert positions() == before and not changes, changes
        assert app.panes.sashpos(0) == split
        assert tree.selection() == (root,) and tree.focus() == root and tree.item(root, 'open')
        assert all(w.winfo_ismapped() for w in static)

    try:
        panel.categories.buttons['格式化文档'].invoke()
        stable()
        wp = panel.regions.buttons['WP']
        wp.invoke()
        stable()
        assert app.workspace.master is panel and app.workspace.winfo_ismapped()
        # Square children must not cover the panel corners when a page opens.
        assert panel.menu.winfo_x() > 0 and panel.menu.winfo_y() > 0
        assert app.workspace.winfo_y() + app.workspace.winfo_height() < panel.winfo_height()
        if app.flow.winfo_ismapped():
            # Click the card's background, away from both lines of text.
            card = app.flow.find_withtag('step1')[0]
            assert app.flow.type(card) == 'image'
            x, y, right, bottom = app.flow.bbox(card)
            if right <= app.flow.winfo_width():
                app.flow.event_generate('<Button-1>', x=right - round(8 * app.ui_scale),
                                        y=(y + bottom) // 2)
                assert app.selected_step == 1
                app.select_step(0)
                stable()
        for name in ['批量处理数据', '格式化文档'] * 3:
            panel.categories.buttons[name].invoke()
            stable()
            assert panel.regions.buttons['WP'] is wp
            assert app.category == name and app.task.get() == UI_TASKS[name][0]
        panel.categories.buttons['修复文档'].invoke()
        stable()
        assert not panel.regions.winfo_ismapped()
        panel.categories.buttons['批量处理数据'].invoke()
        stable()
        for page in ('regions', 'categories'):
            app.back_button.invoke()
            stable()
            assert app.page == page
    finally:
        for widget, event, binding in bindings:
            widget.unbind(event, binding)


def check_mod_opener(app, press):
    import shortcuts

    def record():
        app.mod_key_button.invoke()
        app.update()
        dialog = app.grab_current()
        assert dialog.title() == '打开模组编辑器 · 快捷键'
        return dialog

    def close_editor():
        dialog = app.grab_current()
        assert dialog.title() == '模组编辑器' and app.mod_switch.instate(['selected'])
        press(dialog, '<Control-m>')
        assert app.grab_current() is dialog
        press(dialog, '<Escape>')
        assert app.grab_current() is None and app.mod_switch.instate(['!selected'])

    assert app.mod_key_button.cget('text') == '(Ctrl + M)'
    press(app, '<Control-m>')
    close_editor()
    app.mod_switch.invoke()
    close_editor()
    dialog = record()
    for key in ('<Control-e>', '<Control-Alt-p>'):
        press(dialog, key)
        assert app.grab_current() is dialog
    press(dialog, '<Control-Alt-Shift-Right>')
    assert app.grab_current() is None and app.open_editor_hint.get() == '(Ctrl + E)'
    assert app.mod_key_button.cget('text') == '(Ctrl + Alt + Shift + Right)'
    saved = EditorSettings(app.settings.home).data
    assert saved['shortcuts'][shortcuts.OPEN_MOD_EDITOR] == 'Ctrl+Alt+Shift+Right'
    press(app, '<Control-m>')
    assert app.grab_current() is None
    press(app, '<Control-Alt-Shift-Right>')
    close_editor()

    original = app.geometry()
    split = app.panes.sashpos(0)
    app.geometry(f'{round(1500*app.ui_scale)}x{app.winfo_height()}+10000+10000')
    app.update()
    for width in (1300, 720, 480, 330, 240, 1300):
        app.panes.sashpos(0, round(width * app.ui_scale))
        check_header(app)
    app.geometry(original)
    app.update()
    app.panes.sashpos(0, split)
    dialog = record()
    next(w for w in dialog.winfo_children()[0].winfo_children()
         if isinstance(w, ttk.Button) and w.cget('text') == '恢复默认').invoke()
    check_header(app)
    assert app.mod_key_button.cget('text') == '(Ctrl + M)'


def check_mods(app, content, press):
    """Also exercise the windowed executable's own Python worker without a console."""
    from mod_dialogs import _create
    from mod_store import generate_key, sign, update_hashes
    from unittest.mock import patch
    import time

    store = app.mods.store
    project = content.parent.parent

    def wait(dialog):
        deadline = time.monotonic() + 50
        while dialog.running and time.monotonic() < deadline:
            app.update()
            time.sleep(.02)
        app.update()
        assert not dialog.running and not errors, errors

    def manage(title, selected, expected):
        app.update()
        fixed = (*app.home_controls, app.mod_panel, app.settings_button, app.blacklist_button)
        before = [w.winfo_geometry() for w in fixed]
        buttons = {b.cget('text'): b for b in app.editor_tools.winfo_children()}
        assert {'添加 Mods', '删除 Mods'} <= buttons.keys()
        assert app.mod_switch.cget('text') == '模组编辑器'
        buttons[title].invoke()
        popup = app.grab_current()
        wait(popup)
        assert popup.title() == title
        if title == '删除 Mods':
            assert not popup.checked
            for mid in selected:
                popup.toggle(mid)
        else:
            assert set(popup.rows) == set(selected)
        assert popup.checked == set(selected)
        with patch('mod_dialogs._confirm_changes', return_value=True) as confirmation:
            popup.apply()
            wait(popup)
            assert set(confirmation.call_args.args[3]) == set(expected)
            assert not popup.rows
        popup.close()
        app.update()
        assert all(w.winfo_ismapped() for w in fixed)
        assert before == [w.winfo_geometry() for w in fixed]

    folder = _create(store.mods, 'test.count')
    key = project / 'temporary.pem'
    generate_key(key)
    sign(folder, key)
    app.mods.refresh()
    check_empty_menu(app)
    errors = []
    with patch('mod_dialogs._confirm', return_value=True), \
         patch('mod_dialogs.messagebox.showerror', side_effect=lambda *a, **kw: errors.append(a)):
        manage('添加 Mods', ['test.count'], ['test.count'])
    assert list(app.mods.menu) == ['我的工具']
    check_mod_opener(app, press)
    pages = project / 'pages'
    pages.mkdir()
    (pages / '文档.md').write_text('# Hello', encoding='utf8')
    app.set_project(project, None, pages)
    app.choose_category('我的工具')
    check_header(app)
    app.choose_region('test.count')
    check_header(app)
    assert not app.collection_selector.winfo_ismapped() and not app.source_input.winfo_ismapped()
    app.config_button.invoke()
    app.update()
    popup = app.grab_current()
    assert popup.title().endswith('统计文章 · 配置')
    popup.destroy()
    # A broken edit must have no effect on the installed copy.
    (folder / 'format.py').write_text('raise RuntimeError("wrong copy")', encoding='utf8')
    app.start_button.invoke()
    assert app.busy
    assert app.mod_switch.instate(['disabled']) and app.editor_switch.instate(['disabled'])
    deadline = time.monotonic() + 45
    while app.busy and time.monotonic() < deadline:
        app.update()
        time.sleep(.02)
    assert not app.busy
    assert app.mod_switch.instate(['!disabled']) and app.editor_switch.instate(['!disabled'])
    log = app.log.get('1.0', 'end')
    assert '1 篇 .md 文章' in log, log
    assert app.settings.data['article_dir'] == 'pages'
    assert 'source' not in app.settings.data and 'collection' not in app.settings.data
    app.show_categories()
    addon = _create(store.mods, 'test.extra')
    manifest = addon / 'manifest.json'
    data = json.loads(manifest.read_text(encoding='utf8'))
    data['dependencies'] = {'test.count': '*'}
    manifest.write_text(json.dumps(data), encoding='utf8')
    update_hashes(addon)
    with patch('mod_dialogs._confirm', return_value=True), \
         patch('mod_dialogs.messagebox.showerror', side_effect=lambda *a, **kw: errors.append(a)):
        manage('添加 Mods', ['test.extra'], ['test.extra'])
        assert set(app.mods.menu['我的工具']) == {'test.extra', 'test.count'}
        manage('删除 Mods', ['test.count'], ['test.count', 'test.extra'])
    check_empty_menu(app)
    assert not store.installed()
    assert folder.exists() and addon.exists()
    store.rollback()
    assert len(store.installed()) == 2
    store.disable()
    app.mods.refresh()
    check_empty_menu(app)
    home = project / 'test-home'
    home.mkdir()
    app.settings = EditorSettings(home)
    install_test_preset(app.mods.store)
    app.mods.refresh()
    app.set_project(project, None, content)
    check_mod_switching(app)
    app.choose_category('格式化文档')
    app.choose_region('WP')
    original = app.task.get()
    app.collection.set('DF')
    app.source.set(str(content))
    app.select_task('提取 Base64 文件')
    assert app.collection.get() == 'CTF' and not app.source.get()
    app.select_task(original)
    assert app.collection.get() == 'DF' and Path(app.source.get()) == content
    app.save_settings()
    assert app.settings.data['task_settings']['process']['source'] == 'src/content'
    app.show_categories()


def run(Editor):
    import tempfile
    temporary = tempfile.TemporaryDirectory()
    app = Editor(visible=False, settings=EditorSettings(Path(temporary.name)))

    def press(widget, sequence):
        # Tk routes generated key events to the focused widget.
        import time
        deadline = time.monotonic() + 2
        while True:
            widget.update()
            widget.focus_force()
            widget.update()
            if widget.focus_get() is widget:
                break
            if time.monotonic() >= deadline:
                raise AssertionError(f'Cannot focus {widget} for {sequence}')
            time.sleep(0.01)
        widget.event_generate(sequence, when='now')
        app.update()

    try:
        check_empty_menu(app)
        with temporary as temp:
            (Path(temp) / 'package.json').write_text('{}', encoding='utf8')
            content = Path(temp).resolve() / 'src/content'
            content.mkdir(parents=True)
            (content / '_Prepare').mkdir()
            (content / '_hidden.md').touch()
            (content / 'a_b.md').touch()
            app.geometry('900x620+10000+10000')
            app.deiconify()
            app.update()
            check_app_name(app)
            app.settings.data["frontmatter_mode"] = "blog"  # Explicitly test the legacy blog form.
            app.project.set(temp)
            assert app.open_editor_hint.get() == '(Ctrl + E)'
            press(app, '<Control-e>')
            dialog = app.grab_current()
            dialog.geometry('+10000+10000')
            body = dialog.winfo_children()[0]
            buttons = body.winfo_children()[-1].winfo_children()
            original = simpledialog.askstring
            try:
                simpledialog.askstring = lambda *a, **kw: 'Exp'
                buttons[1].invoke()
                dialog.update()
                tree = body.winfo_children()[1].winfo_children()[0]
                tree.focus_force()
                dialog.update()
                press(tree, '<Escape>')
                dialog.update()
                assert tree.exists('Exp') and tree.exists('a_b.md')
                assert not tree.exists('_Prepare') and not tree.exists('_hidden.md')
                assert not tree.selection()
                press(tree, '<Up>')
                assert tree.selection() == ('a_b.md',)
                press(tree, '<Down>')
                assert tree.selection() == ('Exp',)
                press(tree, '<Escape>')
                dialog.update()
                assert tree.exists('Exp') and dialog.winfo_exists()
                toggle = body.winfo_children()[0].winfo_children()[1]
                toggle.invoke()
                assert tree.exists('_Prepare') and tree.exists('_hidden.md')
                tree.selection_set('_Prepare')
                buttons[2].invoke()
                toggle.invoke()
                assert tree.exists('Exp') and not tree.exists('_Prepare')
                tree.selection_set('Exp')
                buttons[2].invoke()
                simpledialog.askstring = lambda *a, **kw: '测试'
                buttons[0].invoke()
                form = app.grab_current().winfo_children()[0]
                confirm = form.winfo_children()[1].winfo_children()[1]
                cards = form.winfo_children()[2].winfo_children()[0].winfo_children()
                assert confirm.instate(['disabled'])
                for card, value in zip(cards, ('测试', 'published', '2026-02-30', '[]', '2026-01-01')):
                    card.winfo_children()[-1].insert(0, value)
                assert confirm.instate(['disabled'])
                date = cards[2].winfo_children()[-1]
                date.delete(0, 'end')
                date.insert(0, '2026-12-04')
                assert confirm.instate(['!disabled'])
                app.update()
                date.focus_force()
                app.update()
                press(date, '<Return>')
                assert confirm.winfo_exists()
                form.winfo_toplevel().focus_force()
                app.update()
                press(form.winfo_toplevel(), '<Return>')
            finally:
                simpledialog.askstring = original
            assert app.document_path == content / 'Exp/测试.md'
            assert app.document_path.is_file()
            header = read(app.document_path)
            assert app.body_editor.get('1.0', 'end-1c') == ''
            text = app.body_editor
            import blog_preview
            assert Path(blog_preview.__file__).with_suffix('.mjs').is_file()
            assert app.desk.active == app.document_path and text.writing_tools
            assert app.resources.document == app.document_path
            app.update()
            text.focus_force()
            app.update()
            for _ in range(3):
                press(text, '<Control-z>')
            assert not text.edit_modified()
            text.insert('1.0', '测试')
            for _ in range(3):
                press(text, '<Control-z>')
            assert text.get('1.0', 'end-1c') == ''
            text.edit_redo()
            text.edit_redo()
            assert text.get('1.0', 'end-1c') == '测试'
            text.edit_undo()
            text.edit_reset()
            app.configure_keys()
            settings = app.grab_current()
            frame = settings.winfo_children()[0]
            heading_key = frame.winfo_children()[1].winfo_children()[7]
            save_keys = frame.winfo_children()[-1].winfo_children()[1]
            heading_key.invoke()
            press(settings, '<Control-f>')
            assert save_keys.instate(['disabled'])
            heading_key.invoke()
            press(settings, '<F8>')
            save_keys.invoke()
            assert json.loads(app.settings.path.read_text('utf8'))['shortcuts']['标题 3'] == 'F8'
            press(text, '<F8>')
            assert text.get('1.0','end-1c') == '### '
            press(text, '<Control-Alt-Key-0>')
            app.configure_keys()
            footer = app.grab_current().winfo_children()[0].winfo_children()[-1]
            footer.winfo_children()[0].invoke()
            footer.winfo_children()[1].invoke()
            press(text, '<Control-Alt-Key-3>')
            assert text.get('1.0','end-1c') == '### '
            press(text, '<Control-Alt-Key-0>')
            press(text, '<Control-f>')
            field = app.grab_current().winfo_children()[0]
            preview = app.grab_current().winfo_children()[1]
            field.insert('1.0', r'(k = \frac{3x_1^2}{2y_1} \pmod p)')
            app.update()
            preview.event_generate('<Configure>')
            app.update()
            assert preview.photo is not None and preview.photo.height() > 10
            field.delete('1.0','end')
            field.insert('1.0', r'x_0=8S \mod 11')
            press(field, '<Control-Return>')
            text.render()
            assert len(text.photos) == 1
            press(text, '<Return>')
            press(text, '<Control-Alt-d>')
            text.insert('insert', '# code')
            text.render()
            assert text.blocks and len(text.photos) == 1
            assert 1 in text.code_rows.values()
            assert text.tag_ranges('syntax_comment')
            text.delete('1.0','end')
            text.insert('insert','x^2')
            press(text, '<Control-Alt-f>')
            press(app.grab_current().winfo_children()[0], '<Control-Return>')
            press(text, '<Return>')
            text.render()
            assert len(text.photos) == 1
            text.delete('1.0','end')
            from types import SimpleNamespace
            target_dir = content / 'Other Folder'
            target_dir.mkdir()
            target = target_dir / 'target.md'
            target.touch()
            app.refresh_directory_tree()
            tree = app.directory_tree
            root_item = tree.get_children()[0]
            assert tree.item(root_item, 'text') == 'content'
            other = next(item for item in tree.get_children(root_item)
                         if tree.item(item, 'text') == target_dir.name)
            app.open_tree_node(other)
            tree.selection_set(tree.get_children(other)[0])
            _, _, data = app.drag_content_file(None)
            event = SimpleNamespace(data=app.tk.call('list', *data),
                                    x_root=text.winfo_rootx()+10, y_root=text.winfo_rooty()+10)
            assert text.drop_files(event) == COPY
            assert '[target.md](../Other%20Folder/target.md)' in text.get('1.0','end-1c')
            text.delete('1.0','end')
            items = app.formatting_row.winfo_children()
            buttons = [item for item in items if isinstance(item, ttk.Button)]
            assert len(buttons) == 11 and sum(isinstance(item, ttk.Separator) for item in items) == 2
            assert all(button.cget('image') and not button.cget('text') for button in buttons)
            fence = chr(96)*3
            sample_code = 'before\n\n'+fence+'python\nprint(1)\n'+fence+'\n\nafter'
            text.insert('1.0',sample_code)
            text.render()
            anchor = text.tk.call('tk::TextAnchor',text._w)
            text.mark_set(anchor,'4.3')
            assert text.code_selection('4.3','7.2') == ('4.3','4.8')
            text.drag_bounds = text.code_bounds('4.3')
            text.mark_set('insert','7.0')
            assert text.index('insert') == '4.8'
            text.mark_set('insert','1.0')
            assert text.index('insert') == '4.0'
            text.drag_bounds = None
            # Check the selection before Tk gets an idle cycle to repaint it.
            text.see('4.3')
            app.update()
            x, y, _, h = text.bbox('4.3')
            text.event_generate('<ButtonPress-1>', x=x+1, y=y+h//2)
            assert text.drag_bounds == ('4.0', '4.8')
            top = text.index('@0,0'), text.dlineinfo('@0,0')[1]
            for outside, limit, span in ((text.winfo_height()+60, '4.8', ('4.3','4.8')),
                                         (-60, '4.0', ('4.0','4.3'))):
                text.event_generate('<Leave>', state=256, x=x, y=outside)
                for dx in range(6):
                    text.event_generate('<B1-Motion>', x=x+dx, y=outside)
                    assert text.index('insert') == limit
                    assert tuple(map(str, text.tag_ranges('sel'))) == span
                    assert text.selection_job is None and text.drag_scroll_job is None
                app.update()
                assert (text.index('@0,0'), text.dlineinfo('@0,0')[1]) == top
                text.event_generate('<Enter>', state=256, x=x, y=y+h//2)
            text.event_generate('<ButtonRelease-1>', x=x, y=y+h//2)
            assert text.drag_bounds is None
            text.tag_remove('sel', '1.0', 'end')
            text.mark_set('insert', '4.3')
            press(text, '<Control-Shift-End>')
            assert text.index('insert') == '4.8'
            assert tuple(map(str, text.tag_ranges('sel'))) == ('4.3','4.8')
            text.tag_remove('sel', '1.0', 'end')
            text.mark_set(anchor,'7.2')
            assert text.code_selection('4.3','7.2') == ('3.0','7.2')
            text.tag_add('sel','4.3','7.2')
            text.tag_remove('sel','7.2','end')
            app.update()
            assert tuple(map(str,text.tag_ranges('sel'))) == ('3.0','7.2')
            text.tag_remove('sel','1.0','end')
            text.mark_set('insert','7.0')
            press(text,'<BackSpace>')
            assert text.get('1.0','end-1c') == 'before\n\nafter'
            text.edit_undo()
            assert text.get('1.0','end-1c') == sample_code
            text.delete('1.0','end')
            text.insert('1.0','Sample')
            text.tag_add('sel','1.0','1.end')
            buttons[2].invoke()
            assert text.get('1.0','end-1c') == '<strong>Sample</strong>'
            assert 'hidden' in text.tag_names('1.1')
            text.tag_remove('sel','1.0','end')
            text.format_selection('右对齐')
            assert text.tag_ranges('align_right')
            text.delete('1.0','end')
            attachment = Path(temp) / '样例.zip'
            attachment.write_bytes(b'test')
            app.document_front = '---\ndownloadDir: /Download/test\n---\n'
            text.insert('1.0', '段落\n续行\n\n下一段')
            app.update()
            event = SimpleNamespace(x_root=text.winfo_rootx()+text.winfo_pixels(text.cget('padx'))+10,y_root=text.winfo_rooty()+18,
                                    data=app.tk.call('list',str(attachment)))
            assert text.drag_position(event) == COPY
            assert text.drop_files(event) == COPY
            text.render()
            assert len(text.photos) == 1
            assert text.get('1.0','end-1c').startswith('段落\n续行\n\n<a href="%')
            text.edit_separator()
            text.delete('4.0','4.end')
            assert '<a href=' not in text.get('1.0','end')
            text.edit_undo()
            text.render()
            original_link = text.get('1.0','end-1c')
            text.mark_set('insert','4.8')
            text.render()
            text.delete('4.8','4.9')
            assert text.get('1.0','end-1c') == original_link and text.photos
            app.mode_button.invoke()
            assert not text.photos
            app.mode_button.invoke()
            assert not text.tag_ranges('hidden')
            app.mode_button.invoke()
            assert text.photos and text.get('1.0','end-1c') == original_link
            pending_download = Path(temp)/'public/Download/test/样例.zip'
            assert not pending_download.exists()
            assert text.assets.downloads[pending_download].read_bytes() == b'test'
            text.edit_undo()
            assert text.get('1.0','end-1c') == '段落\n续行\n\n下一段'
            from PIL import Image
            pics = Path(temp) / 'public/Picture/test'
            pics.mkdir(parents=True)
            Image.new('RGB',(32,20)).save(pics/'1.png')
            Image.new('RGB',(24,16)).save(pics/'2.jpg')
            text.image_dir = '/Picture/test'
            sample = '<img src="1.png" />\n![](/Picture/test/2.jpg)\n<img src="missing.png" />'
            text.insert('1.0',sample)
            text.render()
            assert len(text.photos) == 3
            text.mark_set('insert','end-1c')
            for letter in 'abc':
                text.insert('insert',letter)
                assert len(text.photos) == 3
                assert 'hidden' in text.tag_names('1.5')
            text.delete('end-4c','end-1c')
            text.edit_separator()
            text.insert('end-1c', '\n\nplain')
            text.edit_separator()
            photo_names = tuple(text.image_names())
            text.insert('end-1c','word')
            assert tuple(text.image_names()) == photo_names
            assert text.get('1.0','end-1c').endswith('plainword')
            text.edit_undo()
            assert text.get('1.0','end-1c').endswith('plain')
            text.edit_redo()
            assert text.get('1.0','end-1c').endswith('plainword')
            text.edit_undo()
            text.edit_undo()
            photo_names = tuple(text.image_names())
            text.mark_set('insert', '2.0')
            text.tag_add('sel', '1.0', '2.end')
            app.update()
            assert tuple(text.image_names()) == photo_names
            assert 'hidden' in text.tag_names('1.5')
            text.tag_remove('sel', '1.0', 'end')
            assert sorted(photo.width() for _,photo in text.photos)[:2] == [24,32]
            assert text.get('1.0','end-1c').startswith(sample)
            text.edit_undo()
            text.insert('1.0','<!-- hidden -->')
            text.render()
            assert 'hidden' in text.tag_names('1.2')
            app.document_front = header
            text.delete('1.0','end')
            app.body_editor.insert('1.0', '# 测试\n<img />')
            assert app.save_body()
            assert read(app.document_path) == header + '# 测试\n<img />'
            app.edit_front()
            form = app.grab_current().winfo_children()[0]
            form.winfo_children()[2].winfo_children()[0].winfo_children()[0].winfo_children()[-1].insert(0, '修改')
            form.winfo_children()[1].winfo_children()[1].invoke()
            assert split_document(read(app.document_path))[0]['title'] == '修改'
            assert app.body_editor.get('1.0', 'end-1c') == '# 测试\n<img />'
            app.document_front = app.document_front.replace('---\n','---\nimageDir: /Picture/test\n',1)
            text.image_dir = '/Picture/test'
            text.delete('1.0','end')
            text.insert('1.0','### 答案\n\nflag')
            text.mark_set('insert','1.end')
            press(text,'<Return>')
            text.render()
            app.update()
            assert text.index('insert') == '3.0' and 'hidden' not in text.tag_names('insert')
            assert text.bbox('insert') and text.bbox('5.0'), (
                text.winfo_geometry(), text.bbox('insert'), text.bbox('5.0'),
                app.mode_heading.winfo_geometry(), app.mode_title.winfo_ismapped(),
                [w.winfo_reqwidth() for w in app.mode_heading.winfo_children()],
                text.yview())
            assert text.bbox('insert')[1] < text.bbox('5.0')[1]
            text.insert('insert','中文测试')
            app.update()
            assert text.get('1.0','end-1c') == '### 答案\n\n中文测试\n\nflag'
            box = text.bbox('insert')
            assert abs(int(text.tk.call('tk','caret',text._w,'-x')) - box[0]) <= 1
            assert int(text.tk.call('tk','caret',text._w,'-y')) == box[1]
            text.delete('1.0','end')
            text.insert('1.0','first\n\nsecond')
            text.mark_set('insert','3.0')
            press(text,'<BackSpace>')
            assert text.get('1.0','end-1c') == 'firstsecond'
            text.edit_undo()
            assert text.get('1.0','end-1c') == 'first\n\nsecond'
            text.delete('1.0','end')
            text.insert('1.0','first\n\nsecond')
            text.mark_set('insert','1.2')
            text.render()
            press(text,'<Down>')
            assert text.index('insert').startswith('3.'), text.index('insert')
            press(text,'<Up>')
            assert text.index('insert').startswith('1.')
            text.mark_set('insert','end-1c')
            press(text,'<Return>')
            from PIL import ImageGrab
            previous = ImageGrab.grabclipboard
            try:
                ImageGrab.grabclipboard = lambda: Image.new('RGB',(30,20))
                press(text,'<Control-v>')
            finally:
                ImageGrab.grabclipboard = previous
            assert '3.png' in text.get('1.0','end') and not (pics/'3.png').exists()
            assert app.save_body() and (pics/'3.png').exists()
            text.edit_undo()
            assert app.save_body() and not (pics/'3.png').exists()
            text.edit_redo()
            assert app.save_body() and (pics/'3.png').exists()
            assert '4.png' in text.assets.add(pics/'1.png')
            # Exercise a clipped image at the top of a scrolled, editable page.
            Image.new('RGB', (80, 640)).save(pics/'tall.png')
            text.delete('1.0', 'end')
            gallery = '<img src="tall.png" />\n\n' * 6
            body = gallery + '测试段落\n\n' + sample_code + '\n\n$x$\n\n' + '下一段\n\n'*30
            text.insert('1.0', body)
            text.mark_set('insert', '13.end')
            text.edit_reset()
            app.update()
            text.yview('13.0')
            text.yview_scroll(-min(120, text.winfo_height()//3), 'pixels')
            app.update()
            original_y = text.dlineinfo('13.0')[1]
            assert text.dlineinfo('11.0')[1] < 0
            names = tuple(text.image_names())
            press(text, '<Return>')
            assert text.index('insert') == '15.0'
            assert text.dlineinfo('13.0')[1] == original_y
            assert text.bbox('15.0') and text.bbox('15.0')[1] > text.bbox('13.0')[1]
            assert text.blocks == [(19, 21)] and text.code_rows == {20: 1}
            assert text.math_ranges[0][0] == '25.0'
            text.insert('insert', '中文')
            app.update()
            assert tuple(text.image_names()) == names
            assert text.dlineinfo('13.0')[1] == original_y
            text.edit_undo()
            text.edit_undo()
            app.update()
            assert text.get('1.0', 'end-1c') == body
            assert text.dlineinfo('13.0')[1] == original_y
            text.mark_set('insert', '18.end')
            text.see('insert')
            app.update()
            names = tuple(text.image_names())
            press(text, '<Return>')
            text.insert('insert', 'return 2')
            assert text.blocks == [(17, 20)] and text.code_rows == {18: 1, 19: 2}
            assert tuple(text.image_names()) == names
            assert text.get('19.0', '19.end') == 'return 2'
            text.delete('1.0', 'end')
            protected = '<div>\n内容\n</div>'
            text.insert('1.0', protected)
            text.insert('2.1', '不允许')
            assert text.get('1.0', 'end-1c') == protected
            sample = '# 总览\n\n'+fence+'python\n# 注释\n'+fence+'\n\n### 题目\n\n正文'
            text.delete('1.0', 'end')
            text.insert('1.0', sample)
            text.edit_modified(False)
            app.update()
            outline = text.outline
            assert outline.items == {1: (1, '总览'), 7: (3, '题目')}
            assert outline.canvas.cget('background') == text.cget('background') == BG
            width = text.winfo_width()
            outline.open()
            app.update()
            assert outline.expanded and text.winfo_width() == width
            outline.jump(7)
            app.update()
            assert outline.active == 7 and text.index('insert') == '7.4'
            assert not text.edit_modified() and text.get('1.0', 'end-1c') == sample
            outline.close()
            tick = chr(96)
            text.insert('end-1c', ' ' + tick + 'sum(x)' + tick)
            assert text.tag_ranges('inline_code') and app.writing.job is not None
            assert app.save_body()
            previous = app.document_original
            stamp = app.document_path.stat().st_mtime_ns
            text.insert('end-1c', ' 改动')
            app.writing.cancel()
            app.writing.autosave()
            history = app.writing.history
            assert history.read(history.pending()) == previous + ' 改动'
            assert app.document_original == read(app.document_path) == previous
            assert app.document_path.stat().st_mtime_ns == stamp and text.edit_modified()
            app.writing.restore_version(previous)
            assert text.edit_modified() and app.writing.reviewing
            assert app.writing.current_document() == previous
            assert read(app.document_path) == previous
            text.edit_undo()
            assert text.get('1.0','end-1c').endswith(' 改动')
            text.edit_modified(False)
            app.editor_switch.invoke()
            app.editor_switch.invoke()
            footer = app.grab_current().winfo_children()[0].winfo_children()[-1]
            next(b for b in footer.winfo_children() if b.cget('text') == '取消').invoke()
            assert app.page == 'categories'
            check_new_article(app, content, press)
            from gui_extensions import check_extensions
            check_extensions(app, content, press)
            check_mods(app, content, press)
        assert len(CATEGORIES) == 3
        for category in ('格式化文档', '批量处理数据'):
            app.choose_category(category)
            assert app.page == 'regions'
            assert [b.cget('text') for b in app.navigation_buttons] == [*app.mods.menu, 'WP']
            app.choose_region('Note')
            assert app.page == 'regions' and app.region is None
            app.choose_region('WP')
            assert app.page == 'workspace' and app.region == 'WP'
            assert tuple(app.task_buttons) == UI_TASKS[category]
            app.busy = True
            app.go_back()
            assert app.page == 'workspace'
            app.busy = False
            app.go_back()
            assert app.page == 'regions'
            app.go_back()
            assert app.page == 'categories'
        app.choose_category('修复文档')
        assert app.page == 'workspace' and app.region is None
        assert tuple(app.task_buttons) == UI_TASKS['修复文档']
        # Logs belong to their stage even when several stages arrive in one poll.
        app.task.set('修复 SVG')
        app.reset_workflow()
        app.events.put(('stage', ('准备', 0)))
        app.events.put(('text', 'prepare-only\n'))
        app.events.put(('stage', ('CTF / 修复 SVG', 0)))
        app.events.put(('text', 'svg-only\n'))
        app.events.put(('prompt', 'test prompt'))
        app.poll()
        assert app.steps[1]['state'] == '等待输入'
        assert 'svg-only' in app.log.get('1.0', 'end')
        assert 'prepare-only' not in app.log.get('1.0', 'end')
        app.select_step(0)
        assert 'prepare-only' in app.log.get('1.0', 'end')
        assert 'svg-only' not in app.log.get('1.0', 'end')
        app.begin_step('完成汇总', 1)
        assert app.selected_step == 0 and app.steps[1]['state'] == '有错误'
        app.finish_workflow('完成', 1)
        app.reset_workflow()
        app.begin_step('准备', 0)
        app.finish_workflow('已停止', 0)
        assert app.steps[0]['state'] == '已停止'
        assert app.steps[1]['state'] == '未执行'
        app.waiting_for_input = False
        # Reserve the input bar before allocating the remaining space to logs.
        app.geometry('760x500+10000+10000')
        app.deiconify()
        app.update()
        assert app.input.winfo_ismapped()
        assert app.input.winfo_rooty() >= app.winfo_rooty()
        assert app.input.winfo_rooty() + app.input.winfo_height() <= app.winfo_rooty() + app.winfo_height()
        assert app.log.winfo_ismapped()
        if app.step_picker.winfo_ismapped():
            app.step_picker.current(1)
            app.step_picker.event_generate('<<ComboboxSelected>>')
            app.update()
            assert app.selected_step == 1 and app.steps[1]['title'] in app.step_picker.get()
            app.select_step(0)
        else:
            assert app.flow.winfo_ismapped()
        # Exercise the same drop callback used by Explorer, including Tcl paths with spaces.
        import tempfile
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'public'
            child = root / '中文 空格'
            child.mkdir(parents=True)
            app.busy = True
            app.waiting_for_input = True
            app.directory_root = root
            outside = SimpleNamespace(data=app.tk.call('list', temporary))
            assert app.drop_directory(outside) == REFUSE_DROP
            assert app.waiting_for_input and app.answers.empty()
            accepted = SimpleNamespace(data=app.tk.call('list', str(child)))
            assert app.drop_directory(accepted) == COPY
            assert app.answers.get_nowait() == str(child.resolve())
            assert not app.waiting_for_input
            app.events.put(('prompt', AttachmentPrompt('测试回溯', child)))
            app.poll()
            app.update_idletasks()
            assert app.undo_button.winfo_ismapped()
            assert app.input.bindtags()[0] == 'EditorShortcut'
            press(app.input, '<Control-z>')
            app.update()
            assert app.answers.get_nowait() is BACK
            assert not app.undo_button.winfo_ismapped()
            files = (child / 'a.zip', child / 'b.zip')
            titles = ('甲', '乙')
            def picker_prompt(choices, candidate=None):
                app.events.put(('prompt', AttachmentPrompt('选择', child, files=files, titles=titles,
                                                           choices=choices, candidate=candidate)))
                app.poll()
                app.update()
            picker_prompt((), files[1])
            picker = app.picker
            assert str(picker.transient()) == str(app)
            assert picker.files.selection() == ('b.zip',)
            press(picker.files, '<Up>')
            press(picker.files, '<Return>')
            assert app.answers.get_nowait() == 'a.zip'
            picker_prompt((files[0],))
            assert picker.files.tag_has('used', 'a.zip')
            assert picker.files.selection() == ('b.zip',)
            assert 'a.zip' in picker.queue.get('1.0', '1.end')
            picker.queue.event_generate('<MouseWheel>', delta=-120)
            press(picker.files, '<Control-z>')
            assert app.answers.get_nowait() is BACK
            picker_prompt(())
            assert not picker.files.tag_has('used', 'a.zip')
            picker_prompt(files)
            press(picker.files, '<Return>')
            assert app.answers.get_nowait() == ''
            app.close_picker()
            app.busy = False
    except Exception:
        import tempfile
        import traceback
        report = traceback.format_exc()
        (Path(tempfile.gettempdir()) / 'Editor-gui-self-test.log').write_text(report, encoding='utf8')
        if sys.stderr:
            print(report, file=sys.stderr)
        raise SystemExit(1)
    finally:
        app.destroy()

"""Browse community works and manage local installations without loading any shared code."""

from pathlib import Path
from time import monotonic

from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.inputs import ComboBox
from ok.ui.qt.widget.CustomTab import CustomTab
from PySide6.QtCore import QSignalBlocker, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QBoxLayout,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QVBoxLayout,
)
from shiboken6 import isValid

from src.gui.workshop_detail import DetailDialog, thumbnail
from src.gui.workshop_dialogs import (
    Jobs,
    LoginDialog,
    PublishDialog,
    SourceDialog,
    WorkshopDialog,
    button,
    confirm,
    plain,
    read_archive,
)
from src.workshop import installer, store
from src.workshop.client import WorkshopClient


def share_work(owner, directory, kind):
    page = owner.window().findChild(WorkshopTab)
    if page and page.client:
        owner.window().switch_to(page)
        PublishDialog(page, directory, kind).open()


def _sync(client):
    items = client.updates(installer.tracked_versions(origin=client.origin))
    if items:
        installer.apply_updates(items, origin=client.origin)
    updates = {(item["work_id"], item["version_id"]): item["latest"] for item in items}
    count = sum(_has_update(row, updates, client.origin) for row in installer.installed_versions(client.origin))
    return updates, count


def _version_key(row):
    return row["work_id"], row["version_id"]


def _has_update(row, updates, origin):
    latest = updates.get(_version_key(row))
    if row["origin"] != origin or not latest or latest["id"] == row["version_id"]:
        return False
    return row["revoked"] or tuple(map(int, latest["version"].split("."))) > tuple(map(int, row["version"].split(".")))


class BlocklistDialog(WorkshopDialog):
    def __init__(self, page):
        super().__init__(page, page.tr("黑名单"))
        self.body.addWidget(plain(self.tr("登录后的屏蔽和解除操作会计入作者统计，作者只能看到账号数量。"), "secondary"))
        self.entries = QListWidget()
        self.body.addWidget(self.entries)
        self.remove = button(self.tr("解除屏蔽"), self._remove)
        self.body.addWidget(self.remove)
        self.remove.setEnabled(False)
        self.entries.currentRowChanged.connect(lambda row: self.remove.setEnabled(row >= 0))
        actor = page.user["id"] if page.user else None
        self.jobs.run(
            lambda: store.get_blocklist(origin=self.client.origin, managing_actor=actor), self._populate, self.error
        )

    def _populate(self, rules):
        for group, entries in rules.items():
            for key, label in entries.items():
                display = f"AP-{key}  {label}" if group == "works" else f"@{label}  (#{key})"
                entry = QListWidgetItem(display, self.entries)
                entry.setData(Qt.ItemDataRole.UserRole, (group, key))
        if self.entries.count() == 0:
            self.status.setText(self.tr("黑名单为空"))

    def _remove(self):
        entry = self.entries.currentItem()
        if entry is None:
            return
        group, key = entry.data(Qt.ItemDataRole.UserRole)
        self.entries.setEnabled(False)
        self.remove.setEnabled(False)

        def done():
            self.entries.takeItem(self.entries.row(entry))
            self.entries.setEnabled(True)
            self.remove.setEnabled(self.entries.currentRow() >= 0)
            if self.entries.count() == 0:
                self.status.setText(self.tr("黑名单为空"))

        def failed(error):
            self.entries.setEnabled(True)
            self.remove.setEnabled(True)
            self.error(error)

        self.page._change_block(
            group, key, None, lambda: isValid(self) and done(), lambda error: isValid(self) and failed(error)
        )


class InstalledDialog(WorkshopDialog):
    def __init__(self, page, row):
        super().__init__(page, row["name"], 540)
        self.resize(540, 340)
        self.row = row
        self.uid = row["id"]
        self.status.setText(page.local_status(row))
        self.body.addWidget(plain(f"{row['name']}   {row['version']}", "subtitle"))
        self.body.addWidget(plain(str(row["path"]), "secondary"))
        actions = QHBoxLayout()
        actions.addWidget(button(self.tr("打开目录"), self._folder))
        actions.addWidget(button(self.tr("查看源码"), self._inspect))
        if row["trusted"]:
            actions.addWidget(button(self.tr("取消信任"), lambda: self._trust(None)))
        elif not row["revoked"]:
            actions.addWidget(button(self.tr("查看并信任"), self._review, primary=True))
        self.body.addLayout(actions)
        if row["work_id"] and row["origin"] == page.client.origin:
            self.body.addWidget(button(self.tr("作品详情"), self._online))
        self.body.addStretch()
        actions = QHBoxLayout()
        if row["can_rollback"]:
            actions.addWidget(button(self.tr("回退版本"), self._rollback))
        actions.addWidget(button(self.tr("卸载"), self._uninstall))
        actions.addStretch()
        actions.addWidget(button(self.tr("关闭"), self.reject))
        self.body.addLayout(actions)

    def _online(self):
        self.jobs.run(lambda: self.client.get(f"/works/{self.row['work_id']}"), self._details)

    def _details(self, work):
        self.accept()
        DetailDialog(self.page, work).open()

    def _folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(self.row["path"]).resolve())))

    def _inspect(self):
        self.jobs.run(
            lambda: installer.inspect_installed(self.uid), lambda info: SourceDialog(self.page, info).open_over(self)
        )

    def _review(self):
        def show(info):
            SourceDialog(self.page, info, lambda: self._trust(info["digest"])).open_over(self)

        self.jobs.run(lambda: installer.inspect_installed(self.uid), show)

    def _trust(self, digest):
        self._change(lambda: installer.set_trust(self.uid, digest))

    def _rollback(self):
        if self.page.confirm_change(self, self.tr("回退版本"), self.row):
            self._change(lambda: installer.rollback(self.uid, preserve=self.row["modified"]))

    def _uninstall(self):
        if self.page.confirm_change(self, self.tr("卸载"), self.row, remove=True):
            self._change(lambda: installer.uninstall(self.uid, preserve=self.row["modified"]))

    def _change(self, action):
        self.setEnabled(False)
        self.page.jobs.run(action, self._changed, self._failed)

    def _failed(self, error):
        if isValid(self):
            self.setEnabled(True)
            self.error(error)

    def _changed(self, _):
        if isValid(self):
            self.accept()
            self.page.refresh_catalog()
            self.page._installed_changed()


class WorkshopTab(CustomTab):
    name = "创意工坊"
    icon = "grid"
    add_after_default_tabs = False
    page_size = 12
    update_cache_seconds = 60

    def __init__(self, client=None):
        super().__init__()
        self.user = None
        self.updates = {}
        self.checking = False
        self.check_again = False
        self.last_sync = None
        self.managing_installed = False
        self.pending_covers = []
        self.summary_epoch = 0
        self.awaiting_open_summary = False
        self.summary_dialog = None
        self.summary_messages = []
        self.failed_blocks = {}
        self.latest_block_change = {}
        self.generation = 0
        self.page_number = 1
        self.jobs = Jobs(self, self.error)
        self.status_names = {
            "pending": self.tr("待审核"),
            "published": self.tr("已发布"),
            "rejected": self.tr("未通过"),
            "revoked": self.tr("已撤销"),
            "disabled": self.tr("已下架"),
        }
        self.notice = plain("", "secondary")
        self.notice.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        try:
            self.client = client or WorkshopClient()
        except ValueError as exc:
            self.client = None
            self.add_widget(self.notice)
            self.error(str(exc))
            return
        self.header = QHBoxLayout()
        self.header_title = QHBoxLayout()
        self.header.addLayout(self.header_title)
        self.header_title.addWidget(plain(self.tr("创意工坊"), "subtitle"))
        self.header_title.addStretch()
        self.header_title.addWidget(button(self.tr("导入 ZIP"), self._import, icon="download"))
        self.header_title.addWidget(
            button(self.tr("分享作品"), lambda: PublishDialog(self).open(), primary=True, icon="plus")
        )
        self.header_actions = QHBoxLayout()
        self.header_actions.addStretch()
        self.manage_installed = button(self.tr("管理已安装"), lambda: self.show_scope("installed"))
        self.header_actions.addWidget(self.manage_installed)
        self.login = button(self.tr("使用 GitHub 登录"), self._login)
        self.header_actions.addWidget(self.login)
        self.header.addLayout(self.header_actions)
        self.addLayout(self.header)
        filters = QHBoxLayout()
        self.back_to_browse = button(self.tr("返回浏览"), lambda: self.show_scope(self.scope.currentData()))
        self.back_to_browse.hide()
        filters.addWidget(self.back_to_browse)
        self.scope = ComboBox()
        for key, label in (
            ("all", self.tr("浏览作品")),
            ("mine", self.tr("我的投稿")),
            ("favorites", self.tr("我的收藏")),
            ("subscriptions", self.tr("我的订阅")),
        ):
            self.scope.addItem(label, key)
        self.kind = ComboBox()
        self.kind.addItem(self.tr("全部类型"), "")
        for key in ("route", "patrol", "combat"):
            self.kind.addItem(self.kind_name(key), key)
        self.sort = ComboBox()
        for key, label in (
            ("updated", self.tr("最近更新")),
            ("downloads", self.tr("下载最多")),
            ("likes", self.tr("点赞最多")),
            ("rating", self.tr("评分最高")),
        ):
            self.sort.addItem(label, key)
        for selector in (self.scope, self.kind, self.sort):
            selector.currentIndexChanged.connect(self._reset)
            filters.addWidget(selector)
        filters.addStretch()
        manage_blocks = button(self.tr("黑名单"), lambda: BlocklistDialog(self).open())
        manage_blocks.setEnabled(self.client is not None)

        filters.addWidget(button(self.tr("刷新"), self.refresh, icon="refresh"))
        self.addLayout(filters)
        search = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText(self.tr("作品名、作者、标签或分享码 AP-123"))
        self.query.returnPressed.connect(self._reset)
        search.addWidget(self.query, 1)
        self.tag = QLineEdit()
        self.tag.setPlaceholderText(self.tr("精确标签"))
        self.tag.setMaximumWidth(140)
        self.tag.returnPressed.connect(self._reset)
        search.addWidget(self.tag)
        search.addWidget(button(self.tr("搜索"), self._reset, icon="search"))
        self.addLayout(search)
        self.add_widget(self.notice)
        self.retry_sync = button(self.tr("重试同步"), self._retry_block_sync)
        self.retry_sync.hide()
        self.add_widget(self.retry_sync)
        self.sync_status = plain("", "secondary")
        self.sync_status.hide()
        self.add_widget(self.sync_status)
        self.cards = QVBoxLayout()
        self.cards.setSpacing(10)
        self.addLayout(self.cards)
        paging = QHBoxLayout()
        self.previous = button(self.tr("上一页"), lambda: self._move(-1))
        self.next = button(self.tr("下一页"), lambda: self._move(1))
        self.count = plain("", "secondary")
        paging.addWidget(self.previous)
        paging.addWidget(self.count)
        paging.addStretch()
        paging.addWidget(manage_blocks)
        paging.addWidget(self.next)
        self.addLayout(paging)
        self.vBoxLayout.setSpacing(12)
        self.vBoxLayout.addStretch()
        # Revocations apply even when the user never opens this tab.
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._check_updates)
        self.timer.start(2 * 60 * 60 * 1000)
        QTimer.singleShot(0, self, self._check_updates)
        self.cover_timer = QTimer(self)
        self.cover_timer.setSingleShot(True)
        self.cover_timer.setInterval(60)
        self.cover_timer.timeout.connect(self._visible_covers)
        self.verticalScrollBar().valueChanged.connect(self._schedule_covers)
        self.verticalScrollBar().rangeChanged.connect(self._schedule_covers)

    def kind_name(self, kind):
        if kind == "patrol":
            return self.tr("巡游")
        return self.tr("路线") if kind == "route" else self.tr("战斗方案")

    def showEvent(self, event):
        super().showEvent(event)
        if not self.client:
            return
        self.awaiting_open_summary = True
        if self.user:
            self.author_summary()
        self._load()
        if self.last_sync is None or monotonic() - self.last_sync >= self.update_cache_seconds:
            self._check_updates()

    def hideEvent(self, event):
        self._dismiss_summary()
        super().hideEvent(event)

    def _dismiss_summary(self):
        self.summary_epoch += 1
        self.summary_messages.clear()
        if self.summary_dialog is not None:
            self.summary_dialog.close()
            self.summary_dialog = None

    def author_summary(self):
        self.awaiting_open_summary = False
        client = self.client
        if client is None or not self.user or not self.isVisible():
            return
        epoch = self.summary_epoch
        actor = self.user["id"]

        def ready(result):
            if epoch != self.summary_epoch or not self.isVisible() or not isinstance(result, dict):
                return
            if result.get("viewer_id") != actor or result.get("eligible") is not True:
                return
            authors, works = result.get("author_count"), result.get("work_count")
            if any(type(value) is not int or value < 0 for value in (authors, works)):
                return
            self.summary_messages.append(
                self.tr("有 {authors} 个登录账号屏蔽了你，有 {works} 个登录账号屏蔽了你的路线作品。").format(
                    authors=authors, works=works
                )
            )
            self._next_summary()

        self.jobs.run(lambda: client.get("/me/blocklist-summary"), ready, lambda _: None)

    def _next_summary(self):
        if self.summary_dialog is not None or not self.summary_messages:
            return
        dialog = QMessageBox(self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle(self.tr("黑名单统计"))
        dialog.setText(self.summary_messages.pop(0))
        self.summary_dialog = dialog

        def finished(_):
            self.summary_dialog = None
            self._next_summary()

        dialog.finished.connect(finished)
        dialog.open()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout_header()
        self._schedule_covers()

    def _layout_header(self):
        viewport = self.viewport()
        if viewport is None or not hasattr(self, "header"):
            return
        margins = self.vBoxLayout.contentsMargins()
        available = viewport.width() - margins.left() - margins.right()
        required = self.header_title.sizeHint().width() + self.header.spacing() + self.header_actions.sizeHint().width()
        direction = QBoxLayout.Direction
        self.header.setDirection(direction.TopToBottom if required > available else direction.LeftToRight)

    def _schedule_covers(self):
        if getattr(self, "pending_covers", None):
            self.cover_timer.start()

    def _visible_covers(self):
        if not self.isVisible():
            return
        visible, waiting = [], []
        for url, label in self.pending_covers:
            if isValid(label):
                (waiting if label.visibleRegion().isEmpty() else visible).append((url, label))
        self.pending_covers = waiting
        if not visible:
            return
        generation = self.generation

        def show(images):
            if generation != self.generation:
                return
            for url, label in visible:
                if isValid(label) and url in images:
                    thumbnail(self.jobs, self.client, url, label, cached=images[url])

        client = self.client
        if client is None:
            return
        urls = [url for url, _ in visible]
        self.jobs.run(lambda: client.covers(urls), show, lambda _: None, cover=True)

    def set_user(self, user):
        old_actor = self.user.get("id") if self.user else None
        new_actor = user.get("id") if user else None
        if old_actor != new_actor:
            self._dismiss_summary()
            for manager in self.findChildren(BlocklistDialog):
                manager.close()
            client = self.client
            if client is not None and user and user.get("id"):
                actor = user["id"]
                self.jobs.run(
                    lambda: store.pending_blocks(client.origin, actor), self._restore_pending, blocklist=True
                )
        self.user = user if user and user.get("login") else None
        self.login.setText(
            self.tr("退出登录") + "  @" + self.user["login"] if self.user else self.tr("使用 GitHub 登录")
        )
        self._layout_header()
        self._show_sync_retry()

    def _login(self):
        if not self.user:
            LoginDialog(self).open()
        elif confirm(self, self.tr("退出登录"), "@" + self.user["login"]):

            def clear(error=None):
                self.set_user(None)
                self.show_scope("all")
                if error:
                    self.error(error)

            client = self.client
            if client is not None:
                self.jobs.run(client.logout, clear, clear)

    def message(self, text):
        self.notice.setText(text)
        self.notice.setVisible(bool(text))

    def error(self, message):
        self.message(self.tr("操作失败。{error}").format(error=message))

    def refresh(self):
        self.refresh_catalog()
        self._check_updates()

    def refresh_catalog(self):
        if self.client is not None:
            self.client.invalidate()
        self._load()

    def _check_updates(self):
        if self.checking:
            return
        self.checking = True
        if self.last_sync is None:
            self.sync_status.setText(self.tr("正在检查更新…"))
            self.sync_status.show()
        self.jobs.run(lambda: _sync(self.client), self._synced, self._sync_failed)

    def _installed_changed(self):
        self.last_sync = None
        self._set_update_count(0)
        self.check_again = self.checking
        self._check_updates()

    def _finish_update_check(self):
        self.checking = False
        if self.check_again:
            self.check_again = False
            self._check_updates()
            return False
        return True

    def _set_update_count(self, count):
        label = self.tr("管理已安装")
        if count:
            label += f" ({count})"
        self.manage_installed.setText(label)
        self.manage_installed.setToolTip(self.tr("{count} 项可更新").format(count=count) if count else "")
        self._layout_header()

    def _synced(self, result):
        if not self._finish_update_check():
            return
        self.updates, count = result
        self.last_sync = monotonic()
        self._set_update_count(count)
        self.sync_status.hide()
        if self.managing_installed:
            self._load(clear_message=False)

    def _sync_failed(self, error):
        if not self._finish_update_check():
            return
        self.last_sync = None
        self.updates = {}
        self._set_update_count(0)
        self.sync_status.setText(self.tr("未能同步更新和撤销状态。{error}").format(error=error))
        self.sync_status.show()
        if self.managing_installed:
            self._load(clear_message=False)

    def show_scope(self, scope):
        self.managing_installed = scope == "installed"
        with QSignalBlocker(self.scope), QSignalBlocker(self.kind):
            if not self.managing_installed:
                self.scope.setCurrentIndex(self.scope.findData(scope))
            self.kind.setCurrentIndex(0)
        self.query.clear()
        self.tag.clear()
        self._reset()

    def _reset(self):
        self.page_number = 1
        self._load()

    def _move(self, delta):
        self.page_number += delta
        self._load()

    def _load(self, *, clear_message=True):
        self.generation += 1
        generation = self.generation
        local = self.managing_installed
        self.scope.setVisible(not local)
        self.back_to_browse.setVisible(local)
        self.sort.setVisible(not local)
        self.next.setEnabled(False)
        self.previous.setEnabled(self.page_number > 1)
        if clear_message:
            self.message("")
        self.count.setText(self.tr("正在读取作品…"))
        self.pending_covers.clear()
        while self.cards.count():
            item = self.cards.takeAt(0)
            card = item.widget() if item is not None else None
            if card is not None:
                card.hide()
                card.deleteLater()
        query_text = self.query.text().strip()
        tag_text = self.tag.text().strip()
        kind_filter = self.kind.currentData()
        page_num = self.page_number
        page_limit = self.page_size
        params = {
            "scope": self.scope.currentData(),
            "type": kind_filter,
            "sort": self.sort.currentData(),
            "q": query_text,
            "tag": tag_text,
            "page": page_num,
            "limit": page_limit,
        }
        client = self.client
        origin = client.origin if client is not None else None
        updates = self.updates

        def load():
            if not local:
                if client is None:
                    return {"items": [], "total": 0, "viewer": None}
                result = client.catalog(**{k: v for k, v in params.items() if v})
                rules = store.get_blocklist(origin=client.origin)
                visible = [
                    item
                    for item in result["items"]
                    if str(item["id"]) not in rules["works"] and str(item.get("author_id")) not in rules["authors"]
                ]
                return {**result, "visible": visible}
            query = query_text.casefold()
            rows = [
                row
                for row in installer.installed()
                if (not kind_filter or kind_filter == row["type"])
                and (not tag_text or tag_text in row["manifest"].get("tags", []))
                and query
                in " ".join(
                    (row["name"], row["directory"], f"AP-{row['work_id']}", *row["manifest"].get("tags", []))
                ).casefold()
            ]
            rows.sort(key=lambda row: not _has_update(row, updates, origin))
            start = (page_num - 1) * page_limit
            return {"items": rows[start : start + page_limit], "total": len(rows)}

        def render(result):
            if self.generation != generation:
                return
            if not local:
                self.set_user(result["viewer"])
                if self.awaiting_open_summary and self.user:
                    self.author_summary()
            total = result["total"]
            if not result["items"] and self.page_number > 1:
                self._reset()
                return
            visible = result.get("visible", result["items"])
            hidden = len(result["items"]) - len(visible)
            for item in visible:
                self._card(item, local)
            self.count.setText(self.tr("第 {page} 页，共 {total} 项").format(page=self.page_number, total=total))
            if hidden:
                self.count.setText(self.count.text() + " · " + self.tr("本页已屏蔽 {count} 项").format(count=hidden))
            self.next.setEnabled(self.page_number * self.page_size < total)
            self.verticalScrollBar().setValue(0)
            self._schedule_covers()

        def failed(error):
            if self.generation == generation:
                self.count.clear()
                self.error(error)

        self.jobs.run(load, render, failed)

    def has_update(self, row):
        return self.client is not None and _has_update(row, self.updates, self.client.origin)

    def local_status(self, row):
        state = self.tr("已信任") if row["trusted"] else self.tr("未信任")
        if row["revoked"]:
            state = self.tr("已撤销")
        if row["modified"]:
            state += "  ·  " + self.tr("本地已修改")
        if self.has_update(row):
            latest = self.updates[_version_key(row)]["version"]
            state += "  ·  " + self.tr("可更新") + f"  {row['version']} → {latest}"
        return state

    def _card(self, item, local):
        card = Card()
        row = QHBoxLayout(card)
        row.setContentsMargins(16, 12, 16, 12)
        row.setSpacing(14)
        if not local and item.get("cover_url"):
            cover = plain()
            cover.setFixedSize(112, 78)
            row.addWidget(cover)
            self.pending_covers.append((item["cover_url"], cover))
        text = QVBoxLayout()
        text.addWidget(plain(f"{item['name']}   {item['version']}", "strong"))
        category = self.kind_name(item["type"])
        row.addLayout(text, 1)
        actions = QVBoxLayout()
        row.addLayout(actions)
        if local:
            text.addWidget(plain(category + "  ·  " + self.local_status(item), "secondary"))
            source = f"{item['origin']}  ·  AP-{item['work_id']}" if item["work_id"] else item["directory"]
            text.addWidget(plain(source, "secondary"))
            if self.has_update(item):
                latest = self.updates[_version_key(item)]
                actions.addWidget(
                    button(self.tr("更新"), lambda: self.download(item["work_id"], latest["id"], self), primary=True)
                )
            action = button(self.tr("管理"), lambda: InstalledDialog(self, item).open())
        else:
            status = self.status_names.get(item["status"], item["status"])
            text.addWidget(plain(f"{category}  ·  @{item['author']}  ·  AP-{item['id']}  ·  {status}", "secondary"))
            tags = "  ".join("#" + tag for tag in item["tags"])
            text.addWidget(
                plain(
                    f"↓ {item['downloads']}     ♥ {item['likes']}     ★ {item['rating'] or '–'}"
                    f" ({item['ratings']})     {tags}",
                    "secondary",
                )
            )
            block = Button(self.tr("屏蔽"), variant="secondary")
            block.setToolTip(self.tr("登录后的屏蔽和解除操作会计入作者统计，作者只能看到账号数量。"))
            menu = QMenu(block)
            menu.addAction(self.tr("屏蔽作品"), lambda: self._block("works", item["id"], item["name"]))
            if item.get("author_id") is not None:
                menu.addAction(self.tr("屏蔽作者"), lambda: self._block("authors", item["author_id"], item["author"]))
            block.setMenu(menu)
            actions.addWidget(block)
            action = button(self.tr("作品详情"), lambda: DetailDialog(self, item).open())
        actions.addWidget(action)
        self.cards.addWidget(card)

    def _block(self, group, key, label):
        self._change_block(group, key, label)

    def _change_block(self, group, key, label, done=None, failed=None):
        client = self.client
        if client is None:
            return
        actor = self.user["id"] if self.user else None
        kind = "work" if group == "works" else "author"
        identity = (actor, kind, int(key))
        blocked = label is not None
        ticket = object()
        if actor is not None:
            self.latest_block_change[identity] = ticket
            self.failed_blocks.pop(identity, None)
            self._show_sync_retry()

        def update():
            should_sync = store.set_blocked(group, str(key), label, origin=client.origin, actor=actor)
            return self._sync_block(client, identity, blocked) if should_sync else None

        def changed(error):
            self._load()
            if actor is not None and self.latest_block_change.get(identity) is ticket:
                self.latest_block_change.pop(identity)
                self._sync_result(identity, blocked, error)
            if done:
                done()

        self.jobs.run(update, changed, failed, blocklist=True)

    def _sync_block(self, client, identity, blocked):
        actor, kind, key = identity
        try:
            client.post("/me/blocklist", {"actor_id": actor, "kind": kind, "target_id": key, "blocked": blocked})
            store.acknowledge_block(client.origin, identity, blocked)
        except Exception as error:
            return str(error)
        return None

    def _restore_pending(self, pending):
        self.failed_blocks.update(pending)
        self._show_sync_retry()

    def _sync_result(self, identity, blocked, error):
        if error is None:
            self.failed_blocks.pop(identity, None)
        else:
            self.failed_blocks[identity] = blocked
            if self.user and self.user["id"] == identity[0]:
                self.message(self.tr("本机黑名单已更新，工坊统计同步失败。{error}").format(error=error))
        self._show_sync_retry()

    def _show_sync_retry(self):
        actor = self.user["id"] if self.user else None
        self.retry_sync.setVisible(any(identity[0] == actor for identity in self.failed_blocks))

    def _retry_pending(self, identity, blocked):
        client = self.client
        if client is None:
            return None
        pending = store.pending_blocks(client.origin, identity[0])
        if pending.get(identity) is blocked:
            return self._sync_block(client, identity, blocked)
        return None

    def _retry_block_sync(self):
        for identity, blocked in list(self.failed_blocks.items()):
            if self.user and self.user["id"] == identity[0]:
                del self.failed_blocks[identity]
                self.jobs.run(
                    lambda key=identity, value=blocked: self._retry_pending(key, value),
                    lambda error, key=identity, value=blocked: self._sync_result(key, value, error),
                    blocklist=True,
                )
        self.message("")
        self._show_sync_retry()

    def confirm_change(self, parent, title, row, *, remove=False):
        message = f"{row['name']}   {row['version']}\n"
        if remove:
            if row.get("type") == "combat":
                message += self.tr("将删除本地文件。若正在使用此战斗方案，将恢复内置方案。")
            else:
                message += self.tr("将删除本地文件。")
        else:
            message += self.tr("将替换当前文件。安装后需重新查看源码并信任。")
        if row["modified"]:
            message += "\n" + self.tr("本地修改将备份到 user_data/workshop/backups。")
        return confirm(parent, title, message)

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(self, self.tr("导入 ZIP"), "", "ZIP (*.zip)")
        if not path:
            return

        def ready(result):
            data, info = result
            manifest = info["manifest"]
            message = f"{manifest['name']}   {manifest['version']}\nSHA-256   {info['sha256']}\n"
            if confirm(self, self.tr("导入 ZIP"), message + self.tr("离线包将独立安装，无法同步更新和撤销状态。")):
                self._install(lambda: installer.install(data), self)

        self.jobs.run(lambda: read_archive(path), ready)

    def download(self, work_id, version_id, parent):
        client = self.client
        if client is None or not parent.isEnabled():
            return
        origin = client.origin
        parent.setEnabled(False)

        def scan_failed(error):
            parent.setEnabled(True)
            parent.error(error)

        def ready(rows):
            parent.setEnabled(True)
            row = next((r for r in rows if r["work_id"] == work_id and r["origin"] == origin), None)
            if row and not self.confirm_change(parent, self.tr("安装"), row):
                return

            def install():
                data, release = client.download(work_id, version_id)
                return installer.install(data, release, preserve=bool(row and row["modified"]))

            self._install(install, parent)

        parent.jobs.run(installer.installed, ready, scan_failed)

    def _install(self, operation, parent):
        parent.setEnabled(False)
        message = self.tr("正在安装…")
        if parent is self:
            self.message(message)
        else:
            parent.status.setText(message)

        def failed(error):
            target = parent if isValid(parent) else self
            target.setEnabled(True)
            target.error(error)

        def installed(row):
            if isValid(parent):
                parent.setEnabled(True)
                if parent is not self:
                    parent.accept()
            self.show_scope("installed")
            self.message(self.tr("安装完成。请在管理中查看源码，确认可信后再运行。"))
            self._installed_changed()
            InstalledDialog(self, row).open()

        self.jobs.run(operation, installed, failed)

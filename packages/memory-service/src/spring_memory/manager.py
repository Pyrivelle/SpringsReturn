"""Independent Qt management client; all data operations use authenticated HTTP."""
import argparse
import hashlib
import json
import re
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, ProxyHandler, build_opener
from urllib.parse import urlparse

from .http_embedding import _NoRedirect


class ManagerClient:
    def __init__(self, config):
        self.config = config
        self.url = config['url'].rstrip('/')
        parsed = urlparse(self.url)
        if parsed.scheme!='http' or parsed.hostname!='127.0.0.1' or parsed.path or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError('Management requires a loopback service URL')
        self.token = Path(config['tokenFile']).read_text(encoding='utf-8').strip()
        if len(self.token)<32:
            raise ValueError('Invalid manager token')
        self.scope = hashlib.sha256(json.dumps([config['appId'],config['agentId'],config['personId']],ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
        self.opener = build_opener(ProxyHandler({}),_NoRedirect())

    def call(self, endpoint, **payload):
        raw = json.dumps(payload,ensure_ascii=False).encode()
        req = Request(self.url+'/v3/adapter/'+endpoint,data=raw,headers={
            'Authorization':'Bearer '+self.token,'X-Memory-Scope':self.scope,'Content-Type':'application/json'})
        try:
            with self.opener.open(req,timeout=20) as response:
                body=response.read(2_000_001)
            if len(body)>2_000_000:
                raise RuntimeError('响应过大，请缩小查询范围。')
            return json.loads(body)['result']
        except HTTPError as error:
            messages={400:'参数无效、记录已变化或来源文件已更新，请刷新后重试。',401:'凭据无效。',403:'当前身份没有权限或来源原话不属于此范围。',503:'服务暂不可用，请稍后重试。'}
            raise RuntimeError(messages.get(error.code,'服务请求失败。')) from None
        except (OSError,ValueError,KeyError):
            raise RuntimeError('无法连接记忆服务，请检查服务状态。') from None

    def manage(self, operation, **payload):
        return self.call('manage_knowledge',operation=operation,**payload)


def run(config_path):
    from PySide6.QtWidgets import QApplication
    app=QApplication.instance() or QApplication([])
    client=ManagerClient(json.loads(Path(config_path).read_text(encoding='utf-8')))
    window=create_window(client)
    window.show()
    app.exec()


def create_window(client, *, qt_binding="PySide6", embedded=False, theme=None, list_factory=None, on_directory_changed=None):
    import os
    if qt_binding=="PyQt6":
        from PyQt6.QtCore import QObject, pyqtSignal as Signal, QRunnable, QThreadPool, Qt, QUrl
        from PyQt6.QtGui import QDesktopServices,QFont,QFontDatabase
        from PyQt6.QtWidgets import (QApplication,QMainWindow,QWidget,QFrame,QScrollArea,QVBoxLayout,QHBoxLayout,QFormLayout,
            QLineEdit,QPushButton,QComboBox,QPlainTextEdit,QTabWidget,QTableWidget,QTableWidgetItem,
            QHeaderView,QSplitter,QLabel,QFileDialog,QMessageBox,QDialog,QDialogButtonBox,QAbstractItemView)
    elif qt_binding=="PySide6":
        from PySide6.QtCore import QObject, Signal, QRunnable, QThreadPool, Qt, QUrl
        from PySide6.QtGui import QDesktopServices,QFont,QFontDatabase
        from PySide6.QtWidgets import (QApplication,QMainWindow,QWidget,QFrame,QScrollArea,QVBoxLayout,QHBoxLayout,QFormLayout,
            QLineEdit,QPushButton,QComboBox,QPlainTextEdit,QTabWidget,QTableWidget,QTableWidgetItem,
            QHeaderView,QSplitter,QLabel,QFileDialog,QMessageBox,QDialog,QDialogButtonBox,QAbstractItemView)
    else:
        raise ValueError("Unsupported Qt binding")
    font_file=Path(os.environ.get('WINDIR','C:/Windows'))/'Fonts/msyh.ttc'
    if font_file.exists():
        font_id=QFontDatabase.addApplicationFont(str(font_file))
        families=QFontDatabase.applicationFontFamilies(font_id)
        if families:
            QApplication.instance().setFont(QFont(families[0],10))

    class Signals(QObject):
        done=Signal(object,object)

    class Job(QRunnable):
        def __init__(self, function):
            super().__init__()
            self.function=function
            self.signals=Signals()

        def run(self):
            try:
                self.signals.done.emit(self.function(),None)
            except Exception as error:
                self.signals.done.emit(None,str(error))

    class Window(QMainWindow):
        def __init__(self):
            super().__init__()
            self.setWindowTitle('记忆管理 · Spring Memory')
            self.resize(1180,780)
            self.client=client
            self.pool=QThreadPool(self)
            self.jobs=set()
            self.rows=[]
            self.diaries=[]
            self.reviews=[]
            self.selected=None
            self.selected_diary=None
            self.busy=False
            base=QFrame() if embedded else QWidget()
            if embedded:
                base.setObjectName("sheet")
            self.setCentralWidget(base)
            layout=QVBoxLayout(base)
            if embedded:
                layout.setContentsMargins(20,16,20,16)
            title=QLabel('记忆管理')
            title.setObjectName('sectionTitle')
            if not embedded:
                title.setStyleSheet('font-size:24px;font-weight:600;margin:8px 0')
            layout.addWidget(title)
            layout.addWidget(QLabel('日卡保留文件来源；事实与事件保留原话、修改理由和版本。'))
            self.tabs=QTabWidget()
            layout.addWidget(self.tabs)
            self.build_memories()
            self.build_diaries()
            self.build_reviews()
            self.status=QLabel('连接记忆服务…')
            self.status.setWordWrap(True)
            layout.addWidget(self.status)
            self.tabs.currentChanged.connect(lambda index:self.refresh_diaries() if index==1 else self.refresh_reviews() if index==2 else None)
            self.setStyleSheet('QMainWindow{background:#f4f6f8} QTableWidget,QPlainTextEdit,QLineEdit{background:white} QPushButton{padding:7px 12px} QTabWidget::pane{border:1px solid #d8dfe6} QLabel{color:#243247}')
            if theme:
                self.setStyleSheet(theme)
                base.setStyleSheet(theme)
            self.invoke(lambda:client.manage('settings'),self.settings_loaded)

        def invoke(self,function,callback=None):
            if self.busy:
                return
            self.busy=True
            self.status.setText('正在处理…')
            job=Job(function)
            self.jobs.add(job)
            def completed(result,error):
                self.jobs.discard(job)
                self.busy=False
                if error:
                    self.status.setText(error)
                    return
                self.status.setText('已完成')
                if callback:
                    callback(result)
            job.signals.done.connect(completed)
            self.pool.start(job)

        def settings_loaded(self,result):
            self.directory.setText(result['directory'])
            if on_directory_changed and result['directory']:
                on_directory_changed(result['directory'])
            self.refresh_memories()

        def table(self,headers):
            if list_factory:
                return list_factory(headers)
            table=QTableWidget(0,len(headers))
            table.setHorizontalHeaderLabels(headers)
            table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            table.horizontalHeader().setSectionResizeMode(1,QHeaderView.ResizeMode.Stretch)
            table.verticalHeader().hide()
            return table

        def fill(self,table,rows,fields):
            if hasattr(table,'set_records'):
                table.set_records(rows,fields)
                return
            table.setRowCount(len(rows))
            for i,row in enumerate(rows):
                for j,field in enumerate(fields):
                    value=str(row.get(field,''))
                    if field in {'memory_type','state','event_state'}:
                        value={'fact':'事实','event':'事件','diary':'日卡','active':'有效','invalidated':'失效',
                            'deleted':'已删除','unspecified':'未指定','ongoing':'进行中','completed':'已完成',
                            'cancelled':'已取消','outdated':'已过时'}.get(value,value)
                    item=QTableWidgetItem(value.replace('\n',' ')[:150])
                    item.setToolTip(value)
                    table.setItem(i,j,item)

        def button(self,label,callback,layout):
            button=QPushButton(label)
            button.clicked.connect(callback)
            layout.addWidget(button)
            return button

        def build_memories(self):
            page=QWidget()
            outer=QVBoxLayout(page)
            bar=QHBoxLayout()
            self.filter_type=QComboBox()
            for name,key in [('全部','all'),('事实','fact'),('事件','event')]:self.filter_type.addItem(name,key)
            self.query=QLineEdit()
            self.query.setPlaceholderText('搜索事实或事件')
            bar.addWidget(self.filter_type)
            bar.addWidget(self.query)
            self.button('刷新',self.refresh_memories,bar)
            self.button('新增',self.new_memory,bar)
            outer.addLayout(bar)
            split=QSplitter()
            self.mem_table=self.table(['类型','内容','状态','进展','版本'])
            self.mem_table.itemSelectionChanged.connect(self.select_memory)
            split.addWidget(self.mem_table)
            editor=QWidget()
            form=QVBoxLayout(editor)
            fields=QFormLayout()
            self.edit_type=QComboBox()
            self.edit_type.addItem('事实','fact');self.edit_type.addItem('事件','event')
            self.content=QPlainTextEdit()
            self.content.setPlaceholderText('记录当前有依据的事实或事件描述')
            self.content.setMaximumHeight(130)
            self.progress=QComboBox()
            for key,label in [('unspecified','未指定'),('ongoing','进行中'),('completed','已完成'),('cancelled','已取消'),('outdated','已过时')]:self.progress.addItem(label,key)
            self.progress.setEnabled(False)
            self.edit_type.currentIndexChanged.connect(lambda _:self.progress.setEnabled(self.edit_type.currentData()=='event'))
            self.day=QLineEdit()
            self.day.setPlaceholderText('可选，YYYY-MM-DD')
            self.source_kind=QComboBox()
            self.source_kind.addItem('关联原话','quote');self.source_kind.addItem('管理员手动确认','manual')
            self.source_kind.addItem('无原话关联','unlinked')
            self.source_ids=QPlainTextEdit()
            self.source_ids.setMaximumHeight(70)
            self.source_kind.currentIndexChanged.connect(lambda _:self.source_ids.clear() if self.source_kind.currentData()=='unlinked' else None)
            self.source_ids.setPlaceholderText('通过“查原话”选择，可关联多条；也可粘贴原话事件 ID')
            self.reason=QLineEdit()
            self.reason.setPlaceholderText('填写确认、纠正或进展变化的理由')
            for label,widget in [('类型',self.edit_type),('内容',self.content),('事件进展',self.progress),('发生日期',self.day),('来源方式',self.source_kind),('来源原话',self.source_ids),('理由',self.reason)]:fields.addRow(label,widget)
            form.addLayout(fields)
            source_bar=QHBoxLayout();self.button('查原话',self.pick_sources,source_bar);form.addLayout(source_bar)
            actions=QHBoxLayout()
            secondary_actions=QHBoxLayout() if embedded else actions
            for index,(label,action) in enumerate([('保存新增','add'),('纠正记录','correct'),('更新进展','progress'),('标为失效','invalidate'),('删除','delete')]):
                self.button(label,lambda checked=False,a=action:self.save_memory(a),secondary_actions if embedded and index>=3 else actions)
            if not embedded:
                form.addLayout(actions)
            self.detail=QPlainTextEdit()
            self.detail.setReadOnly(True)
            self.detail.setPlaceholderText('选择记录后查看来源原话和版本历史')
            if not embedded:
                form.addWidget(self.detail)
            if embedded:
                right=QWidget()
                right_layout=QVBoxLayout(right)
                right_layout.setContentsMargins(0,0,0,0)
                editor_tabs=QTabWidget()
                scroll=QScrollArea()
                scroll.setWidgetResizable(True)
                scroll.setFrameShape(QFrame.Shape.NoFrame)
                scroll.setWidget(editor)
                editor_tabs.addTab(scroll,'编辑记录')
                editor_tabs.addTab(self.detail,'原话与版本')
                right_layout.addWidget(editor_tabs)
                right_layout.addLayout(actions)
                right_layout.addLayout(secondary_actions)
                split.addWidget(right)
            else:
                split.addWidget(editor)
            split.setSizes([510,630])
            outer.addWidget(split)
            self.tabs.addTab(page,'事实与事件')

        def refresh_memories(self):
            self.invoke(lambda:client.manage('list',type=self.filter_type.currentData(),query=self.query.text()),self.memories_loaded)

        def memories_loaded(self,result):
            self.rows=result['items']
            self.fill(self.mem_table,self.rows,['memory_type','content','state','event_state','version'])
            self.status.setText(f'已显示 {len(self.rows)} 条记录（最多500条，可用搜索缩小范围）')

        def new_memory(self):
            self.selected=None
            self.mem_table.clearSelection()
            self.content.clear();self.source_ids.clear();self.reason.clear();self.day.clear();self.detail.clear()
            self.progress.setCurrentIndex(0)

        def select_memory(self):
            row=self.mem_table.currentRow()
            if not self.mem_table.selectedItems() or row<0 or row>=len(self.rows):
                self.selected=None
                return
            item=self.rows[row]
            self.selected=item
            self.content.setPlainText(item['content'])
            self.edit_type.setCurrentIndex(self.edit_type.findData(item['memory_type']))
            self.progress.setCurrentIndex(self.progress.findData(item['event_state']))
            self.source_kind.setCurrentIndex(self.source_kind.findData(item['source_kind']))
            self.day.setText(item['occurred_at']);self.reason.setText(item['reason'])
            key=item['memory_id']
            def loaded(result):
                if self.selected and self.selected['memory_id']==key:
                    self.source_ids.setPlainText('\n'.join(s['event_id'] for s in result['sources'] if s.get('event_id')))
                    lines=['来源原话']
                    lines.extend(f"{s.get('event_id','')}\n{s['content']}\n" for s in result['sources'])
                    lines.append('版本历史')
                    lines.extend(f"v{v['version']} · {v['memory_type']} · {v['event_state']} · {v['state']}\n{v['content']}\n理由：{v['reason']}\n" for v in result['versions'])
                    self.detail.setPlainText('\n'.join(lines))
            self.invoke(lambda:client.manage('details',memory_id=key),loaded)

        def save_memory(self,action):
            if action!='add' and not self.selected:
                self.status.setText('请先选择一条记录。');return
            if action=='add' and self.selected:
                self.status.setText('请先点击“新增”，避免误将编辑内容重复添加。');return
            if action=='delete' and QMessageBox.question(self,'删除记忆','删除该记忆及其版本正文？原始对话保留。')!=QMessageBox.StandardButton.Yes:return
            ids=[key for key in re.split(r'[\s,，]+',self.source_ids.toPlainText().strip()) if key]
            if self.source_kind.currentData()=='quote' and not ids:
                self.status.setText('请选择来源原话，或切换为“管理员手动确认”。');return
            if self.source_kind.currentData()=='manual' and not self.reason.text().strip():
                self.status.setText('请填写手动确认的理由。');return
            if action in {'add','correct'} and not self.content.toPlainText().strip():
                self.status.setText('请填写记忆内容。');return
            if action=='progress' and self.edit_type.currentData()!='event':
                self.status.setText('“更新进展”只适用于事件。');return
            payload=dict(action=action,content=self.content.toPlainText(),type=self.edit_type.currentData(),
                event_state=self.progress.currentData(),source_kind=self.source_kind.currentData(),source_event_ids=ids,
                reason=self.reason.text(),occurred_at=self.day.text().strip())
            if action!='add':payload.update(memory_id=self.selected['memory_id'],expected_version=self.selected['version'])
            self.invoke(lambda:client.call('update_memory',**payload),lambda _:self.after_save())

        def after_save(self):
            self.new_memory()
            self.refresh_memories()

        def pick_sources(self):
            dialog=QDialog(self)
            dialog.setWindowTitle('选择来源原话')
            dialog.resize(820,540)
            layout=QVBoxLayout(dialog)
            bar=QHBoxLayout()
            query=QLineEdit();query.setPlaceholderText('输入原话中的关键词')
            bar.addWidget(query)
            table=self.table(['事件ID','原话','会话'])
            table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            found=[]
            def search():
                def loaded(result):
                    found[:]=[r for r in result['results'] if r.get('speaker_role')=='user']
                    display=[dict(event_id=r.get('source_event_ids',[''])[0],content=r['content'],session=r.get('conversation_id','')) for r in found]
                    self.fill(table,display,['event_id','content','session'])
                self.invoke(lambda:client.call('search_memory',query=query.text(),type='conversation',limit=20),loaded)
            self.button('搜索',search,bar)
            layout.addLayout(bar);layout.addWidget(table)
            layout.addWidget(QLabel('可按 Ctrl 或 Shift 选择多条。只允许使用本身份范围内的用户原话。'))
            buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
            def accept():
                ids=set(self.source_ids.toPlainText().split())
                for index in table.selectionModel().selectedRows():ids.update(found[index.row()].get('source_event_ids',[]))
                self.source_ids.setPlainText('\n'.join(sorted(ids)))
                self.source_kind.setCurrentIndex(0)
                dialog.accept()
            buttons.accepted.connect(accept);buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            dialog.exec()

        def build_diaries(self):
            page=QWidget();layout=QVBoxLayout(page)
            bar=QHBoxLayout();self.directory=QLineEdit();self.directory.setPlaceholderText('选择日卡目录')
            bar.addWidget(self.directory)
            def browse():
                folder=QFileDialog.getExistingDirectory(self,'选择日卡目录',self.directory.text())
                if folder:self.directory.setText(folder)
            self.button('选择目录',browse,bar)
            self.button('保存并重建索引',lambda:self.invoke(lambda:client.manage('configure',directory=self.directory.text()),self.diary_configured),bar)
            layout.addLayout(bar)
            search=QHBoxLayout();self.diary_query=QLineEdit();self.diary_query.setPlaceholderText('筛选日卡条目')
            search.addWidget(self.diary_query);self.button('刷新条目',self.refresh_diaries,search);layout.addLayout(search)
            self.diary_table=self.table(['日期','标题','文件','版本'])
            layout.addWidget(self.diary_table)
            self.diary_text=QPlainTextEdit();self.diary_text.setReadOnly(True);layout.addWidget(self.diary_text)
            self.diary_table.itemSelectionChanged.connect(self.select_diary)
            bottom=QHBoxLayout()
            self.button('打开原文件',lambda:QDesktopServices.openUrl(QUrl.fromLocalFile(self.selected_diary['file_path'])) if self.selected_diary else None,bottom)
            layout.addLayout(bottom)
            self.tabs.addTab(page,'日卡')

        def diary_configured(self,result):
            directory=result.get('directory',self.directory.text())
            self.directory.setText(directory)
            if on_directory_changed:
                on_directory_changed(directory)
            self.refresh_diaries()

        def refresh_diaries(self):
            def loaded(result):
                self.diaries=result['items']
                self.selected_diary=None
                self.diary_text.clear()
                self.fill(self.diary_table,self.diaries,['day','title','filename','version'])
            self.invoke(lambda:client.manage('list',type='diary',query=self.diary_query.text()),loaded)

        def select_diary(self):
            index=self.diary_table.currentRow()
            if index<0 or index>=len(self.diaries):return
            key=self.diaries[index]['diary_id']
            def loaded(result):
                self.selected_diary=result['diary']
                self.diary_text.setPlainText(result['diary']['content'])
            self.invoke(lambda:client.call('read_evidence',diary_id=key),loaded)

        def build_reviews(self):
            page=QWidget();layout=QVBoxLayout(page)
            layout.addWidget(QLabel('每日检查只提出重复或长期未更新事件的建议，不自动修改事实。'))
            bar=QHBoxLayout();self.button('生成／刷新今日检查',self.refresh_reviews,bar);layout.addLayout(bar)
            self.review_table=self.table(['日期','内容','建议'])
            layout.addWidget(self.review_table)
            actions=QHBoxLayout()
            def edit():
                index=self.review_table.currentRow()
                if index<0:return
                self.query.setText(self.reviews[index]['content'])
                self.filter_type.setCurrentIndex(0)
                self.tabs.setCurrentIndex(0)
                self.refresh_memories()
            def dismiss():
                index=self.review_table.currentRow()
                if index<0:return
                key=self.reviews[index]['review_id']
                self.invoke(lambda:client.manage('dismiss',review_id=key),lambda _:self.refresh_reviews())
            self.button('查看并处理记录',edit,actions)
            self.button('忽略建议',dismiss,actions)
            layout.addLayout(actions)
            self.tabs.addTab(page,'待审核')

        def refresh_reviews(self):
            def loaded(result):
                self.reviews=result['reviews']
                self.fill(self.review_table,self.reviews,['day','content','reason'])
            self.invoke(lambda:client.manage('reviews'),loaded)

        def closeEvent(self,event):
            if self.jobs:
                self.status.setText('请等待当前请求完成后再关闭。')
                event.ignore()
            else:
                event.accept()

    return Window()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--config',required=True,help='Private manager JSON configuration')
    run(parser.parse_args().config)


if __name__=='__main__':
    main()

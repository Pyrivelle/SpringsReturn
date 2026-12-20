"""Render the manager with fictional data for local layout inspection."""
import os
import sys
from pathlib import Path
os.environ['QT_QPA_PLATFORM']='offscreen'
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
from spring_memory.manager import create_window


class PreviewClient:
    def manage(self,operation,**kwargs):
        if operation=='settings':return {'directory':'D:/example/cards'}
        if operation=='list':
            if kwargs.get('type')=='diary':return {'items':[dict(day='2026-11-21',title='今天确定的事',filename='2026-11-21.md',version=1,diary_id='diary-preview')]}
            return {'items':[
                dict(memory_id='preview-fact',memory_type='fact',content='日常测试服务使用独立端口。',state='active',event_state='unspecified',version=1,source_kind='quote',occurred_at='',reason='原话确认'),
                dict(memory_id='preview-event',memory_type='event',content='完成记忆管理窗口的第一版。',state='active',event_state='ongoing',version=2,source_kind='quote',occurred_at='2026-11-21',reason='记录进展')
            ]}
        if operation=='details':return {'sources':[dict(event_id='fictional-source-id',content='测试数据：记忆服务与对话程序分别运行。')],
            'versions':[dict(version=1,memory_type='fact',event_state='unspecified',state='active',content='日常测试服务使用独立端口。',reason='根据测试原话添加。')]}
        if operation=='reviews':return {'reviews':[dict(day='2026-11-21',content='示例事件尚在进行中',reason='超过30天没有更新，请核对进展。')]}
        raise ValueError(operation)


app=QApplication([])
window=create_window(PreviewClient())
window.show()
output=Path(sys.argv[1]);output.mkdir(parents=True,exist_ok=True)

def first():
    window.mem_table.selectRow(0)
    QTimer.singleShot(200,second)

def second():
    window.grab().save(str(output/'manager-facts.png'))
    window.tabs.setCurrentIndex(1)
    window.refresh_diaries()
    QTimer.singleShot(200,third)

def third():
    window.grab().save(str(output/'manager-diaries.png'))
    window.tabs.setCurrentIndex(2)
    window.refresh_reviews()
    QTimer.singleShot(200,finish)

def finish():
    window.grab().save(str(output/'manager-reviews.png'))
    window.close()
    app.quit()

QTimer.singleShot(300,first)
app.exec()

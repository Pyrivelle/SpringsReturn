"""Shared desktop palette and controls."""
QSS = """
QWidget#root, QWidget#content, QScrollArea, QStackedWidget#pages { background: #f4f6fa; color: #263247; }
QWidget { color:#263247; font-family: 'Microsoft YaHei UI'; font-size: 13px; }
QDialog#groupProfiles, QDialog#usageDialog { background: #f4f6fa; }
QTableWidget#groupMembers, QTableWidget#usageStages {
    background: white; alternate-background-color: #f8fafe;
    border: 1px solid #dce4f0; border-radius: 10px;
    selection-background-color: #e1e9fa; selection-color: #263d76;
}
QTableWidget#groupMembers QHeaderView::section, QTableWidget#usageStages QHeaderView::section {
    background: #edf1f8; color: #536784; border: 0; padding: 9px 8px; font-weight: 600;
}
QTableWidget#groupMembers::item, QTableWidget#usageStages::item { padding: 3px 8px; border: 0; }
QTableWidget#groupMembers::item:selected, QTableWidget#usageStages::item:selected { background: #e1e9fa; color: #263d76; }
QFrame#sidebar { background: #192338; color: #eef2fa; }
QFrame#sidebar QLabel { color: #c4cede; background: transparent; }
QFrame#sidebar QLabel#brand { color: white; font-size: 23px; font-weight: 700; }
QFrame#sidebar QLabel#subbrand { color: #a9b9d5; font-size: 12px; letter-spacing: 1px; }
QFrame#sidebar QLabel#navGroup { color: #8799b7; font-size: 10px; font-weight: 700; padding-left: 12px; }
QFrame#sidebar QLabel#sidebarService { color: #cbd7e9; font-size: 12px; }
QFrame#sidebar QLabel#serviceDot { color: #70819e; font-size: 16px; }
QFrame#sidebar QLabel#serviceDot[online="true"] { color: #56d79b; }
QFrame#sidebar QPushButton { background: transparent; color: #d3dbea; border: 0; border-radius: 9px; text-align: left; padding: 11px 13px; }
QFrame#sidebar QPushButton:hover, QFrame#sidebar QPushButton[selected="true"] { background: #2d3d5b; color: white; }
QLabel#pageTitle { font-size: 26px; font-weight: 700; color: #1e2a40; }
QLabel#cardTitle { font-size: 17px; font-weight: 700; color: #243149; }
QLabel#muted { color: #66758b; }
QFrame#card { background: white; border: 1px solid #e1e7f0; border-radius: 14px; }
QFrame#card QLabel, QFrame#card QCheckBox { background: transparent; }
QPlainTextEdit#consoleView { background: #0b1013; color: #d5e0e3; border: 1px solid #24363b; border-radius: 7px; padding: 11px; selection-background-color: #264954; }
QPlainTextEdit#consoleView:focus { border-color: #3c6871; }
QFrame#heroCard { background: #e9eefb; border: 1px solid #d5dff4; border-radius: 16px; }
QFrame#heroCard QLabel { background: transparent; }
QFrame#pluginCard { background: white; border: 1px solid #dce4ef; border-radius: 13px; }
QFrame#pluginCard QLabel { background: transparent; border: 0; }
QFrame#chatRail { background: #eef2f8; border-right: 1px solid #dce4ef; }
QLabel#chatRailTitle { font-size: 21px; font-weight: 700; color: #213149; }
QStatusBar { background: #f4f6fa; color: #66758b; }
QFrame#sidebar QPushButton {font-weight:600;}
QWidget#chatPage {background:#f8fafd;}
QFrame#top {background:white;border-bottom:1px solid #e1e7f0;}
QFrame#input {background:white;border:1px solid #dbe3ee;border-radius:13px;}
QFrame#input[active=true] {border-color:#7386db;}
QFrame#mine {background:#e3eafa;border-radius:13px;}
QFrame#answer {background:white;border:1px solid #e2e8f1;border-radius:13px;}
QFrame#service {background:#dfe7f5;border-radius:10px;}
QFrame#notice {background:#e9eefb;border-radius:9px;}
QPlainTextEdit#editor {background:transparent;color:#243149;font-size:15px;border:0;padding:0;}
QPlainTextEdit,QLineEdit,QComboBox,QSpinBox,QDoubleSpinBox {background:#fbfcfe;color:#243149;
    padding:7px;border:1px solid #cdd7e5;border-radius:7px;
    selection-background-color:#5269c8;selection-color:white;}
QComboBox,QLineEdit,QSpinBox,QDoubleSpinBox {min-height:20px;}
QLineEdit:focus,QPlainTextEdit:focus,QSpinBox:focus,QComboBox:focus {border-color:#6274cb;}
QComboBox#choice {padding-right:27px;}
QComboBox#choice::drop-down {width:25px;border:0;}
QSpinBox#number,QDoubleSpinBox#number {padding-right:21px;}
QDoubleSpinBox#number::up-button,QDoubleSpinBox#number::down-button,QSpinBox#number::up-button,QSpinBox#number::down-button {width:24px;border:0;background:transparent;}
QDoubleSpinBox#number::up-arrow,QDoubleSpinBox#number::down-arrow,QSpinBox#number::up-arrow,QSpinBox#number::down-arrow,QComboBox#choice::down-arrow {image:none;width:0;height:0;}
QComboBox QAbstractItemView {background:white;outline:0;selection-background-color:#e3eafa;
    selection-color:#23375b;border:1px solid #dce4ef;padding:4px;}
QScrollArea,QScrollArea > QWidget > QWidget,QScrollArea > QWidget {border:0;background:transparent;}
QScrollBar:vertical {background:transparent;width:9px;margin:0px;}
QScrollBar::handle:vertical {background:#c8d2e3;min-height:26px;border-radius:4px;}
QScrollBar::handle:vertical:hover {background:#95a7cb;}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0px;}
QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {background:none;}
QPushButton {background:#edf1f8;color:#30405d;border:1px solid #dce4ef;
    border-radius:8px;padding:0 15px;font-weight:600;}
QPushButton:hover,QPushButton:checked {background:#e2e9f6;}
QPushButton:pressed {background:#d4dff6;}
QPushButton:disabled {color:#8795aa;}
QPushButton#tool,QPushButton#hint,QPushButton#link,QPushButton#sideButton {background:transparent;border:0;}
QPushButton#tool {padding:0;}
QPushButton#tool:hover,QPushButton#tool:checked {background:#e1e9fa;}
QPushButton#sideButton {padding:0 11px;text-align:left;color:#31415b;font-size:13px;font-weight:400;}
QPushButton#sideButton:hover {background:#e2e9f6;}
QPushButton#sideButton:checked {background:#d4dff6;color:#23375b;font-weight:600;}
QPushButton#join {background:white;color:#30405d;padding:0 8px;}
QPushButton#primary,QPushButton#send,QPushButton#new {background:#5269c8;color:white;border:1px solid #5269c8;}
QPushButton#primary:hover,QPushButton#send:hover,QPushButton#new:hover {background:#4259b6;}
QPushButton#send {border-radius:18px;padding:0;}
QPushButton#primary:disabled,QPushButton#send:disabled {background:#a6b4d8;border-color:#a6b4d8;}
QPushButton#quiet {color:#30405d;padding:0 8px;}
QPushButton#outline {background:white;color:#30405d;padding:0 12px;}
QPushButton#outline:hover {background:#f0f3fb;border-color:#a1b0cd;}
QPushButton#link,QPushButton#hint {padding:0 5px;color:#4d65bd;font-size:12px;}
QPushButton#hint:hover,QPushButton#link:hover {background:#e7edf9;}
QPushButton#danger {color:#a04342;}
QCheckBox {spacing:7px;}
QToolTip {background:#192338;color:#eef2fa;border:0;padding:5px;}
QStatusBar::item {border:0;}
"""

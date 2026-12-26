# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = []
binaries = []
hiddenimports = ['agent.compaction', 'agent.context', 'agent.loop', 'agent.memory', 'agent.prompt_builder', 'agent.tools.file_tools', 'agent.tools.shell_tools', 'agent.tools.search_tools', 'agent.tools.time_tools', 'agent.tools.code_tools', 'agent.tools.registry', 'ai.client', 'ai.gguf', 'ai.hardware', 'ai.model_library', 'ai.optimizer', 'ai.server_manager', 'app.bootstrap', 'app.config', 'app.constants', 'core.events', 'core.file_ops', 'core.project', 'core.project_management', 'core.workspace', 'errors.handler', 'errors.logger', 'errors.messages', 'integrations.explorer', 'memory.json_store', 'memory.schema', 'memory.store', 'ui.main_window', 'ui.project_management', 'ui.project_management.board', 'ui.project_management.dialogs', 'ui.project_management.style', 'ui.project_management.window', 'ui.theme_manager', 'ui.widgets.ai_panel', 'ui.widgets.editor', 'ui.widgets.file_tree', 'ui.widgets.inline_assist', 'ui.widgets.model_load_settings', 'ui.widgets.model_manager', 'ui.widgets.settings_dialog', 'ui.widgets.tab_manager', 'ui.widgets.terminal', 'pygments.lexers.python', 'jedi', 'parso', 'psutil', 'pydantic', 'duckduckgo_search', 'bs4', 'lxml', 'primp', 'pycrdt', 'GPUtil', 'agent', 'agent.tools', 'agent_platform', 'agent_platform.application', 'agent_platform.application.ports', 'agent_platform.application.service', 'agent_platform.bootstrap', 'agent_platform.domain', 'agent_platform.domain.entities', 'agent_platform.domain.events', 'agent_platform.infrastructure', 'agent_platform.infrastructure.json_repository', 'agent_platform.infrastructure.scaffold_engine', 'ai', 'ai.tune_cache', 'app', 'core', 'core.project_index', 'errors', 'integrations', 'memory', 'team', 'team.ai_share', 'team.authentication', 'team.client', 'team.collaboration', 'team.collaboration.crdt_engine', 'team.collaboration.document_adapter', 'team.discovery', 'team.host', 'team.manager', 'team.media', 'team.media.audio', 'team.media.service', 'team.media.video', 'team.messaging', 'team.messaging.service', 'team.permissions', 'team.presence', 'team.presence.follow', 'team.presence.tracker', 'team.project_sync', 'team.protocol', 'team.session', 'team.storage.db', 'team.transfer', 'team.transfer.engine', 'ui', 'ui.agent.formatting', 'ui.agent.theme', 'ui.agent.widgets', 'ui.agent.widgets.chat_view', 'ui.agent.widgets.common', 'ui.agent.widgets.composer', 'ui.agent.widgets.conversation_list', 'ui.agent.widgets.header_bar', 'ui.agent.widgets.inspector', 'ui.agent.widgets.markdown_view', 'ui.agent.widgets.message_view', 'ui.agent.widgets.sidebar', 'ui.common', 'ui.common.file_icons', 'ui.common.icons', 'ui.python_association', 'ui.shell', 'ui.shell.section', 'ui.shell.section_rail', 'ui.team', 'ui.team.chat_sidebar', 'ui.team.host_join_dialog', 'ui.team.lobby_panel', 'ui.team.members_panel', 'ui.team.voice_panel', 'ui.widgets', 'ui.widgets.command_palette', 'ui.widgets.touch_keyboard']
tmp_ret = collect_all('jedi')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('parso')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('pygments')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('duckduckgo_search')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
try:
    tmp_ret = collect_all('tzdata')
    datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
except Exception:
    pass


a = Analysis(
    ['E:/DevRoom/main.py'],
    pathex=['E:/DevRoom'],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='DevRoom',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version='E:/DevRoom/build/devroom_version_info.txt',
    icon=['E:/DevRoom/assets/icons/logo.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='DevRoom',
)

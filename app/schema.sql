-- 作文批改报告平台 · 数据库结构（SQLite / WAL）
-- 与《实施规格书 v1.0-final》§3 数据模型一致。
-- 约定：所有时间字段为本地时间字符串 'YYYY-MM-DD HH:MM:SS'

PRAGMA foreign_keys = ON;

-- ============ 学生（唯一身份 = 7 位学号，永不复用） ============
CREATE TABLE IF NOT EXISTS students (
  id              TEXT PRIMARY KEY,              -- 7 位学号
  name            TEXT NOT NULL,
  class_name      TEXT NOT NULL DEFAULT '',
  exam_no         TEXT,                          -- 考号（可选）
  password_hash   TEXT NOT NULL,
  must_change_pw  INTEGER NOT NULL DEFAULT 1,
  is_active       INTEGER NOT NULL DEFAULT 1,
  session_epoch   INTEGER NOT NULL DEFAULT 0,    -- 停用/重置密码时 +1，立即吊销全部会话
  created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_students_class ON students(class_name);
CREATE INDEX IF NOT EXISTS idx_students_name  ON students(name);
CREATE INDEX IF NOT EXISTS idx_students_exam  ON students(exam_no);

-- ============ 教师（单教师） ============
CREATE TABLE IF NOT EXISTS teacher (
  id              INTEGER PRIMARY KEY CHECK (id = 1),
  username        TEXT NOT NULL UNIQUE,
  password_hash   TEXT NOT NULL,
  must_change_pw  INTEGER NOT NULL DEFAULT 1,
  session_epoch   INTEGER NOT NULL DEFAULT 0
);

-- ============ 小组 ============
CREATE TABLE IF NOT EXISTS groups (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  name        TEXT NOT NULL UNIQUE,
  created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS group_members (
  group_id    INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
  student_id  TEXT NOT NULL,
  PRIMARY KEY (group_id, student_id)
);

-- ============ 文件夹（多级嵌套；学生不可自建；不改变权限） ============
CREATE TABLE IF NOT EXISTS folders (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  parent_id   INTEGER REFERENCES folders(id),
  name        TEXT NOT NULL,
  sort        INTEGER NOT NULL DEFAULT 0,
  created_at  TEXT NOT NULL
);

-- ============ 文件（含纯文本随笔 kind='note'） ============
CREATE TABLE IF NOT EXISTS files (
  id                TEXT PRIMARY KEY,            -- uuid，不透明 ID
  kind              TEXT NOT NULL DEFAULT 'file',-- file | note
  title             TEXT NOT NULL,
  orig_name         TEXT,
  ext               TEXT,
  fmt_key           TEXT NOT NULL,               -- pdf/word/ppt/excel/txt/md/note/image/audio/video/html
  size              INTEGER NOT NULL DEFAULT 0,
  storage_path      TEXT,                        -- 原文件（Web 根外，uuid 命名）
  preview_path      TEXT,                        -- 预览产物（PDF / 净化 HTML）
  preview_status    TEXT NOT NULL DEFAULT 'none',-- none/pending/ready/failed
  preview_error     TEXT,
  folder_id         INTEGER,
  scope_type        TEXT NOT NULL DEFAULT 'none',-- none/grade/class/multi_class/group/multi_student/single
  bound_student_id  TEXT,
  status            TEXT NOT NULL DEFAULT 'published', -- published/withdrawn/deleted
  sent_at           TEXT,                        -- 确认上传的服务器时间（N 天窗口起算点）
  confirmed_at      TEXT,
  deleted_at        TEXT,
  note_body         TEXT,
  purged            INTEGER NOT NULL DEFAULT 0,  -- 清空回收站后=1（物理文件已删，统计仍保留）
  match_status      TEXT,                        -- matched/unmatched/dup_name/multi_match/conflict/manual_rebound
  auto_student_id   TEXT,                        -- 自动识别命中的学生（供教师改绑参考）
  batch_id          TEXT,                        -- 同一次上传会话的批次号（个人报告合并查看用）
  orig_name_snapshot TEXT,                       -- 删除后统计继续显示
  folder_snapshot   TEXT,                        -- 删除时的文件夹名（回收站显示“原文件夹”）
  created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_files_status_sent ON files(status, sent_at);
CREATE INDEX IF NOT EXISTS idx_files_folder      ON files(folder_id);
CREATE INDEX IF NOT EXISTS idx_files_bound       ON files(bound_student_id);

CREATE TABLE IF NOT EXISTS file_scope_targets (
  file_id      TEXT NOT NULL,
  target_type  TEXT NOT NULL,                    -- class / group / student
  target_id    TEXT NOT NULL,
  PRIMARY KEY (file_id, target_type, target_id)
);
CREATE INDEX IF NOT EXISTS idx_fst_file ON file_scope_targets(file_id);
CREATE INDEX IF NOT EXISTS idx_fst_target ON file_scope_targets(target_type, target_id);

-- ============ 成绩 ============
CREATE TABLE IF NOT EXISTS grades (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  title             TEXT NOT NULL,
  orig_name         TEXT,
  storage_path      TEXT,
  sheet_name        TEXT,
  header_rows       INTEGER NOT NULL DEFAULT 1,
  scope_type        TEXT NOT NULL DEFAULT 'none',
  status            TEXT NOT NULL DEFAULT 'published', -- draft/published/withdrawn/deleted
  sent_at           TEXT,
  header_json       TEXT,
  ident_columns_json TEXT,
  created_at        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS grade_scope_targets (
  grade_id     INTEGER NOT NULL,
  target_type  TEXT NOT NULL,
  target_id    TEXT NOT NULL,
  PRIMARY KEY (grade_id, target_type, target_id)
);
CREATE TABLE IF NOT EXISTS grade_rows (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  grade_id      INTEGER NOT NULL,
  student_id    TEXT,
  row_json      TEXT NOT NULL,
  match_status  TEXT NOT NULL DEFAULT 'unmatched',
  raw_name      TEXT,
  raw_class     TEXT,
  raw_no        TEXT
);
CREATE INDEX IF NOT EXISTS idx_grade_rows_grade ON grade_rows(grade_id);
CREATE INDEX IF NOT EXISTS idx_grade_rows_student ON grade_rows(student_id);

-- ============ 查看统计 ============
CREATE TABLE IF NOT EXISTS file_views (
  file_id        TEXT NOT NULL,
  student_id     TEXT NOT NULL,
  first_open     TEXT NOT NULL,
  last_open      TEXT NOT NULL,
  open_count     INTEGER NOT NULL DEFAULT 1,
  total_seconds  INTEGER NOT NULL DEFAULT 0,
  title_snapshot TEXT,
  class_snapshot TEXT,
  PRIMARY KEY (file_id, student_id)
);
CREATE INDEX IF NOT EXISTS idx_file_views_student ON file_views(student_id, file_id);

-- 消息中心「已确认」记录：学生在消息中心点了「全部标为已读」，
-- 把这些文件/成绩标记为已读。与 file_views / grade_views（真实打开统计）解耦，
-- 避免把"已读"混进"打开次数 / 停留时长"等统计口径。
CREATE TABLE IF NOT EXISTS item_reads (
  student_id  TEXT NOT NULL,
  kind        TEXT NOT NULL,      -- file / grade
  item_id     TEXT NOT NULL,
  read_at     TEXT NOT NULL,
  PRIMARY KEY (student_id, kind, item_id)
);
CREATE INDEX IF NOT EXISTS idx_item_reads_student ON item_reads(student_id, kind);

CREATE TABLE IF NOT EXISTS grade_views (
  grade_id    INTEGER NOT NULL,
  student_id  TEXT NOT NULL,
  first_open  TEXT NOT NULL,
  last_open   TEXT NOT NULL,
  open_count  INTEGER NOT NULL DEFAULT 1,
  title_snapshot TEXT,
  class_snapshot TEXT,
  PRIMARY KEY (grade_id, student_id)
);

CREATE TABLE IF NOT EXISTS view_sessions (
  id            TEXT PRIMARY KEY,
  file_id       TEXT NOT NULL,
  student_id    TEXT NOT NULL,
  started_at    TEXT NOT NULL,
  last_beat_at  TEXT NOT NULL,
  visible       INTEGER NOT NULL DEFAULT 1,
  active        INTEGER NOT NULL DEFAULT 1,
  client_token  TEXT
);
CREATE INDEX IF NOT EXISTS idx_vs_active ON view_sessions(student_id, file_id, active);

CREATE TABLE IF NOT EXISTS favorites (
  student_id  TEXT NOT NULL,
  file_id     TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  PRIMARY KEY (student_id, file_id)
);

-- ============ 功能管控（scope: global/class/group/student） ============
CREATE TABLE IF NOT EXISTS settings (
  scope_type  TEXT NOT NULL,
  scope_id    TEXT NOT NULL DEFAULT '',
  key         TEXT NOT NULL,
  value       TEXT NOT NULL,                    -- JSON
  PRIMARY KEY (scope_type, scope_id, key)
);
CREATE INDEX IF NOT EXISTS idx_settings_scope ON settings(scope_type, scope_id);

CREATE TABLE IF NOT EXISTS announcement (
  id          INTEGER PRIMARY KEY CHECK (id = 1),
  content     TEXT NOT NULL DEFAULT '',
  enabled     INTEGER NOT NULL DEFAULT 1,
  updated_at  TEXT
);

-- ============ 外部跳转登录 ============
CREATE TABLE IF NOT EXISTS sso_nonces (
  nonce    TEXT PRIMARY KEY,
  used_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sso_logs (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  ts      TEXT NOT NULL,
  sid     TEXT,
  name    TEXT,
  reason  TEXT,
  detail  TEXT,
  ip      TEXT
);

CREATE TABLE IF NOT EXISTS audit_logs (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  ts      TEXT NOT NULL,
  actor   TEXT,
  action  TEXT NOT NULL,
  detail  TEXT,
  ip      TEXT
);

-- ============ 上传会话（暂存元数据；文件在 data/tmp/<token>/） ============
CREATE TABLE IF NOT EXISTS upload_sessions (
  token       TEXT PRIMARY KEY,
  teacher_id  INTEGER NOT NULL DEFAULT 1,
  created_at  TEXT NOT NULL,
  expires_at  TEXT NOT NULL
);

-- ============ 消息中心（宿主消息总线；插件通过 ctx.notify.push 投递） ============
-- 说明：插件的**业务数据**仍只存在插件自己的库里；这里存的是「投递记录」，
-- 与审计日志同理属于宿主通道 —— 消息中心需要跨插件统一聚合与统计已读。
CREATE TABLE IF NOT EXISTS messages (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  push_id       TEXT NOT NULL,                  -- 同一次推送的批次号（聚合统计用）
  student_id    TEXT NOT NULL,                  -- 收件人学号
  source        TEXT NOT NULL DEFAULT 'plugin',-- plugin / system / teacher
  source_id     TEXT NOT NULL DEFAULT '',       -- 插件 id（source='plugin' 时）
  source_name   TEXT NOT NULL DEFAULT '',       -- 来源展示名（插件名）
  title         TEXT NOT NULL,
  body          TEXT NOT NULL DEFAULT '',
  link          TEXT NOT NULL DEFAULT '',       -- 站内跳转地址（相对路径）
  level         TEXT NOT NULL DEFAULT 'info',   -- info / warn / urgent
  created_at    TEXT NOT NULL,
  read_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_messages_student ON messages(student_id, read_at);
CREATE INDEX IF NOT EXISTS idx_messages_push    ON messages(push_id);

-- ============ AI 服务配置（教师端填写，全局一份，所有功能与插件共用） ============
-- 说明：api_key 用 Fernet 加密后落库，主密钥单独放 data/db/ai_keyring.key（0600），
-- 与 config.ini 的 secret_key 解耦，避免改 secret_key 导致已配置的 KEY 解不开。
-- 取用凭据需声明插件权限 ai.use；平台侧功能经 app/ai.py 直接调用。
CREATE TABLE IF NOT EXISTS ai_settings (
  id          INTEGER PRIMARY KEY CHECK (id = 1),
  api_base    TEXT NOT NULL DEFAULT '',     -- API 地址，如 https://api.openai.com/v1
  api_key_enc TEXT NOT NULL DEFAULT '',     -- Fernet 加密后的 KEY
  model       TEXT NOT NULL DEFAULT '',     -- 模型名（留空 = 服务商默认）
  timeout     INTEGER NOT NULL DEFAULT 60,  -- 单次请求超时（秒）
  enabled     INTEGER NOT NULL DEFAULT 0,   -- 总开关：关闭后功能与插件都取不到凭据
  updated_at  TEXT,
  updated_by  TEXT
);

-- ============ 插件注册表（仅元数据；插件业务数据一律放插件自己的库） ============
CREATE TABLE IF NOT EXISTS plugins (
  id              TEXT PRIMARY KEY,              -- 与 manifest.id 一致
  name            TEXT NOT NULL,
  version         TEXT NOT NULL,
  author          TEXT,
  description     TEXT,
  manifest_json   TEXT NOT NULL,                -- manifest 快照
  package_sha256  TEXT,                        -- 安装包哈希（审计 / 白名单）
  status          TEXT NOT NULL DEFAULT 'enabled',  -- enabled / disabled / error
  exec_mode       TEXT NOT NULL DEFAULT 'inprocess', -- inprocess / subprocess（预留）
  error           TEXT,                        -- 最近一次加载错误
  installed_at    TEXT NOT NULL,
  updated_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_plugins_status ON plugins(status);

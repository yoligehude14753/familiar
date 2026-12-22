-- 合成结构的样例库：只有 DDL，没有用户数据、主机名和采集日期（人工构造的通用结构，不对应任何一台真实机器）。
-- tests/test_live_schema_open.py 用它模拟「线上结构」，断言只看 DDL 结构，不看注释。
-- user_version = 1
CREATE TABLE agent_ingest_files (
  path TEXT PRIMARY KEY, source_id TEXT NOT NULL, agent TEXT NOT NULL, size INTEGER NOT NULL DEFAULT 0, mtime REAL NOT NULL DEFAULT 0,
  offset INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT '{}', closed INTEGER NOT NULL DEFAULT 0, observations INTEGER NOT NULL DEFAULT 0,
  error TEXT, seen_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE apns_live_tokens (node_id TEXT PRIMARY KEY, token TEXT NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE apns_tokens (node_id TEXT PRIMARY KEY, token TEXT NOT NULL, env TEXT NOT NULL, topic TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL, last_error TEXT NOT NULL DEFAULT '');
CREATE TABLE approvals (
  approval_id TEXT PRIMARY KEY, tool TEXT NOT NULL, payload TEXT NOT NULL,
  scope TEXT NOT NULL DEFAULT '{}', origin TEXT NOT NULL DEFAULT 'chat', session_id TEXT,
  status TEXT NOT NULL DEFAULT 'pending', decision TEXT, edited_payload TEXT,
  reason TEXT, created_at REAL NOT NULL, decided_at REAL, card TEXT, message_id TEXT, job_id TEXT, idea_id TEXT, turn_id TEXT, audit INTEGER NOT NULL DEFAULT 0, decided_by TEXT, outcome TEXT, later TEXT, deleted_at REAL);
CREATE TABLE artifacts (
  artifact_id TEXT PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL, path TEXT NOT NULL,
  session_id TEXT, pinned INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, pinned_at REAL, meta TEXT, sha256 TEXT);
CREATE TABLE auth_throttle (
  scope TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE auth_tokens (
  token_hash TEXT PRIMARY KEY, kind TEXT NOT NULL, node_id TEXT, platform TEXT, display_name TEXT,
  expires_at REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, internal INTEGER NOT NULL DEFAULT 0);
CREATE TABLE bg_procs (
  proc_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, command TEXT NOT NULL, cwd TEXT, pid INTEGER,
  status TEXT NOT NULL DEFAULT 'running', exit_code INTEGER, result TEXT, delivered INTEGER NOT NULL DEFAULT 0,
  started_at REAL NOT NULL, finished_at REAL);
CREATE TABLE bots (
  bot_id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, avatar TEXT NOT NULL DEFAULT '', label TEXT NOT NULL DEFAULT '', model TEXT,
  tools TEXT NOT NULL DEFAULT '[]', is_main INTEGER NOT NULL DEFAULT 0, session_id TEXT, created_at REAL NOT NULL, archived INTEGER NOT NULL DEFAULT 0);
CREATE TABLE browser_windows (
  task_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, worker_session_id TEXT, presentation_id TEXT, title TEXT NOT NULL,
  owner_kind TEXT NOT NULL DEFAULT 'main_agent', origin TEXT NOT NULL DEFAULT 'chat', profile TEXT NOT NULL DEFAULT 'default',
  target TEXT NOT NULL DEFAULT 'cloud', device_id TEXT, status TEXT NOT NULL, active_tab TEXT, last_step TEXT,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, closed_at REAL, lost_at REAL);
CREATE TABLE channels_approvals (
  request_id TEXT PRIMARY KEY, hub_approval_id TEXT UNIQUE, approval_id TEXT UNIQUE, session_id TEXT, origin TEXT NOT NULL DEFAULT 'chat',
  message_id TEXT, turn_id TEXT, status TEXT NOT NULL, decision TEXT, revision INTEGER NOT NULL DEFAULT 1, expires_at REAL,
  result TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE channels_messages (
  hub_message_id INTEGER PRIMARY KEY, source TEXT NOT NULL, channel_id TEXT, conversation_key TEXT NOT NULL,
  conversation_title TEXT, sender TEXT, direction TEXT NOT NULL DEFAULT 'in', summary TEXT NOT NULL DEFAULT '',
  sent_at REAL NOT NULL, created_at REAL NOT NULL, from_owner INTEGER);
CREATE TABLE comm_deliveries (
  delivery_id TEXT PRIMARY KEY, from_session TEXT NOT NULL, to_session TEXT NOT NULL, message_id TEXT,
  client_msg_id TEXT UNIQUE, hop INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, created_at REAL NOT NULL,
  delivered_at REAL, error TEXT, text TEXT, meta TEXT, origin TEXT NOT NULL DEFAULT 'comm');
CREATE TABLE comm_idle_subs (
  sub_id TEXT PRIMARY KEY, watcher TEXT NOT NULL, target TEXT NOT NULL, delivery_id TEXT, hop INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, fired_at REAL);
CREATE TABLE compactions (
  compaction_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, first_message_id TEXT, last_message_id TEXT,
  replaced INTEGER NOT NULL, summary_message_id TEXT, summary_text TEXT NOT NULL, flushed INTEGER NOT NULL DEFAULT 0,
  model TEXT, created_at REAL NOT NULL);
CREATE TABLE devices (
  node_id TEXT PRIMARY KEY, platform TEXT, device_family TEXT, display_name TEXT, custom_name TEXT,
  last_seen_at REAL, removed_at REAL, created_at REAL NOT NULL, build TEXT, route TEXT, seen_route TEXT, connected_at REAL, approved_by TEXT, approved_at REAL, approved_route TEXT);
CREATE TABLE editions (
  edition_id TEXT PRIMARY KEY, prompt_id TEXT NOT NULL, kind TEXT NOT NULL, day TEXT NOT NULL,
  title TEXT, trigger TEXT, generated_at REAL NOT NULL);
CREATE TABLE events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, origin_core TEXT NOT NULL DEFAULT 'local',
  type TEXT NOT NULL, payload TEXT NOT NULL, ts REAL NOT NULL, session_id TEXT);
CREATE TABLE feed_mentions (
  mention_id TEXT PRIMARY KEY, message_id TEXT, quote TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL, what TEXT NOT NULL,
  topic TEXT NOT NULL DEFAULT '', until REAL, confidence REAL, created_at REAL NOT NULL, deleted_at REAL);
CREATE TABLE feed_prompts (
  prompt_id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, prompt TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE gen_cards (
  card_id TEXT PRIMARY KEY, kind TEXT NOT NULL, seed_id TEXT, card TEXT NOT NULL, refs TEXT NOT NULL DEFAULT '[]', chart TEXT,
  priority REAL, state TEXT NOT NULL DEFAULT 'ready', reason TEXT, unit_id TEXT, created_at REAL NOT NULL, delivered_at REAL);
CREATE TABLE goal_learning (
  goal_id TEXT PRIMARY KEY, last_studied_at REAL, next_review_at REAL, studies INTEGER NOT NULL DEFAULT 0,
  briefs INTEGER NOT NULL DEFAULT 0, last_disposition TEXT, updated_at REAL);
CREATE TABLE goal_loop_runs (
  run_id TEXT PRIMARY KEY, goal_id TEXT NOT NULL, trigger TEXT NOT NULL, status TEXT NOT NULL, segment TEXT,
  started_at REAL NOT NULL, finished_at REAL, note TEXT, error TEXT, tokens INTEGER NOT NULL DEFAULT 0, steps INTEGER,
  session_id TEXT, message_id TEXT);
CREATE TABLE goal_suggestions (
  suggestion_id TEXT PRIMARY KEY, goal_id TEXT NOT NULL, idea_id TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending', created_at REAL NOT NULL);
CREATE TABLE goal_updates (
  update_id TEXT PRIMARY KEY, goal_id TEXT NOT NULL, title TEXT NOT NULL,
  summary TEXT NOT NULL DEFAULT '', effective_at REAL NOT NULL, source TEXT NOT NULL DEFAULT '');
CREATE TABLE goals (
  goal_id TEXT PRIMARY KEY, parent_id TEXT, title TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '', momentum TEXT NOT NULL DEFAULT '',
  momentum_status TEXT NOT NULL DEFAULT 'on_track', source TEXT NOT NULL DEFAULT 'user_goal',
  status TEXT NOT NULL DEFAULT 'active', thread_session_id TEXT,
  acceptance_rules TEXT NOT NULL DEFAULT '[]', position INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, category TEXT, completed_at REAL, slug TEXT, momentum_at REAL, loop TEXT, loop_cfg TEXT, loop_state TEXT, loop_next_at REAL, loop_wake_at REAL, loop_wake_why TEXT, loop_seen_at REAL, loop_fp TEXT, loop_stall INTEGER NOT NULL DEFAULT 0, loop_fails INTEGER NOT NULL DEFAULT 0, loop_reason TEXT, preset TEXT);
CREATE VIRTUAL TABLE goals_fts USING fts5(title, summary, description, content='goals', content_rowid='rowid', tokenize='trigram');
CREATE TABLE grants (
  grant_id TEXT PRIMARY KEY, tool TEXT NOT NULL, effect TEXT NOT NULL, scope_kind TEXT NOT NULL,
  scope_value TEXT, lifetime TEXT NOT NULL, session_id TEXT, source_approval TEXT,
  created_at REAL NOT NULL, scope_type TEXT, scope_id TEXT);
CREATE TABLE group_deliveries (
  delivery_id TEXT PRIMARY KEY, group_id TEXT NOT NULL, bot_id TEXT NOT NULL, root_message_id TEXT NOT NULL, trigger_message_id TEXT NOT NULL,
  hop INTEGER NOT NULL, created_at REAL NOT NULL, started_at REAL, dropped INTEGER NOT NULL DEFAULT 0);
CREATE TABLE group_members (
  group_id TEXT NOT NULL, bot_id TEXT NOT NULL, joined_at REAL NOT NULL, PRIMARY KEY(group_id, bot_id));
CREATE TABLE groups (
  group_id TEXT PRIMARY KEY, session_id TEXT NOT NULL UNIQUE, name TEXT NOT NULL DEFAULT '', avatar TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL, archived INTEGER NOT NULL DEFAULT 0);
CREATE TABLE harvest_items (
  item_id TEXT PRIMARY KEY, source TEXT NOT NULL, url TEXT NOT NULL UNIQUE, title TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '',
  format_hint TEXT, media TEXT, tags TEXT, card TEXT, use TEXT, reason TEXT, priority REAL,
  state TEXT NOT NULL DEFAULT 'new', unit_id TEXT, fetched_at REAL NOT NULL, delivered_at REAL, seed_kind TEXT, seed_angle TEXT, seed_state TEXT, dup_of TEXT);
CREATE TABLE history_candidates (
  cand_id TEXT PRIMARY KEY, project TEXT NOT NULL, path TEXT NOT NULL DEFAULT '', device TEXT NOT NULL DEFAULT '', name TEXT NOT NULL DEFAULT '',
  items TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'queued', goal_id TEXT, progress TEXT NOT NULL DEFAULT '',
  last_at REAL NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE history_projects (
  project TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', goal TEXT NOT NULL DEFAULT '', progress TEXT NOT NULL DEFAULT '',
  blocker TEXT NOT NULL DEFAULT '', next TEXT NOT NULL DEFAULT '', open TEXT NOT NULL DEFAULT '[]', tools TEXT NOT NULL DEFAULT '[]',
  last_at REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL, device TEXT NOT NULL DEFAULT '');
CREATE TABLE hook_runs (
  run_id TEXT PRIMARY KEY, hook_id TEXT NOT NULL, event_seq INTEGER, status TEXT NOT NULL, result TEXT, error TEXT,
  started_at REAL NOT NULL, finished_at REAL);
CREATE TABLE hooks (
  hook_id TEXT PRIMARY KEY, name TEXT NOT NULL, event TEXT NOT NULL, filter TEXT NOT NULL DEFAULT '{}', prompt TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1, cooldown_s REAL NOT NULL DEFAULT 300, session_id TEXT,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, last_fired_at REAL);
CREATE TABLE hybrid_inputs (
 message_id TEXT PRIMARY KEY,session_id TEXT NOT NULL,text TEXT NOT NULL,meta TEXT NOT NULL,
 reply_target TEXT,status TEXT NOT NULL DEFAULT 'pending',created_at REAL NOT NULL);
CREATE TABLE hybrid_tokens (token_hash TEXT PRIMARY KEY,node_id TEXT NOT NULL,noise_pub TEXT NOT NULL,expires_at REAL NOT NULL);
CREATE TABLE hybrid_turns (
 session_id TEXT PRIMARY KEY,state TEXT NOT NULL,epoch INTEGER,updated_at REAL NOT NULL);
CREATE TABLE idea_bandit (
  domain TEXT NOT NULL, lane TEXT NOT NULL, alpha REAL NOT NULL DEFAULT 1, beta REAL NOT NULL DEFAULT 1,
  decisions INTEGER NOT NULL DEFAULT 0, updated_at REAL, fast_reward_sum REAL NOT NULL DEFAULT 0, fast_observations INTEGER NOT NULL DEFAULT 0, terminal_rewards INTEGER NOT NULL DEFAULT 0, terminal_observations INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(domain, lane));
CREATE TABLE ideas (
  idea_id TEXT PRIMARY KEY, title TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '',
  rationale TEXT NOT NULL DEFAULT '', action TEXT NOT NULL DEFAULT '',
  relevance REAL, novelty REAL, feasibility REAL, value REAL, composite REAL,
  dedup_key TEXT NOT NULL, expires_at REAL NOT NULL, generator TEXT, lane TEXT,
  goal_id TEXT, status TEXT NOT NULL DEFAULT 'active', feedback TEXT,
  build_status TEXT NOT NULL DEFAULT 'not_started', session_id TEXT, created_at REAL NOT NULL, domain TEXT, signal TEXT, self_ratings TEXT, contract TEXT, craft REAL, date_label TEXT, retired_reason TEXT, run_id TEXT, icon TEXT, source TEXT, category_label TEXT, build_summary TEXT, items TEXT, data_connections TEXT, prerequisite_notes TEXT, catalog_id TEXT, catalog_version TEXT);
CREATE VIRTUAL TABLE ideas_fts USING fts5(title, summary, rationale, content='ideas', content_rowid='rowid', tokenize='trigram');
CREATE TABLE ingest_sources (
  source TEXT PRIMARY KEY, platform TEXT NOT NULL, origin TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'idle',
  permission TEXT NOT NULL DEFAULT 'not_required', read_enabled INTEGER NOT NULL DEFAULT 1, sync_enabled INTEGER NOT NULL DEFAULT 1,
  cursor TEXT, last_synced_at REAL, items_count INTEGER NOT NULL DEFAULT 0, error TEXT,
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE inspiration_adoptions (
  catalog_id TEXT PRIMARY KEY, version TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
  skill_ref TEXT NOT NULL, installed_hash TEXT NOT NULL, added_at REAL NOT NULL);
CREATE TABLE inspiration_feedback (
  catalog_id TEXT PRIMARY KEY, kind TEXT NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE inspiration_runs (
  run_id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, catalog_id TEXT NOT NULL,
  catalog_version TEXT NOT NULL, fixture_version TEXT NOT NULL, session_id TEXT,
  status TEXT NOT NULL, blockers TEXT NOT NULL DEFAULT '[]', error TEXT, acceptance_result TEXT, verified_at REAL,
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE login_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, kind TEXT NOT NULL, node_id TEXT, name TEXT, platform TEXT,
  method TEXT, route TEXT, by_node_id TEXT, detail TEXT);
CREATE TABLE memory_changes (
  change_id TEXT PRIMARY KEY, claim_id TEXT NOT NULL, action TEXT NOT NULL, text TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '',
  from_conf REAL, to_conf REAL, other_claim_id TEXT, created_at REAL NOT NULL);
CREATE TABLE memory_claims (
  claim_id TEXT PRIMARY KEY, kind TEXT NOT NULL, text TEXT NOT NULL, source TEXT, quote TEXT,
  status TEXT NOT NULL DEFAULT 'kept', run_id TEXT, created_at REAL NOT NULL, supersedes_claim_id TEXT, target TEXT NOT NULL DEFAULT 'memory', source_message_id TEXT, owed_by TEXT, valid_until REAL, salience INTEGER NOT NULL DEFAULT 2, confidence REAL NOT NULL DEFAULT 0.8, sensitivity TEXT NOT NULL DEFAULT 'normal', first_seen REAL, reinforced_at REAL, retries INTEGER NOT NULL DEFAULT 0, last_error TEXT, merged_at REAL, explicit INTEGER NOT NULL DEFAULT 0, origin TEXT, source_ref TEXT, observed_at REAL, hypothesis INTEGER NOT NULL DEFAULT 0, basis TEXT, evidence TEXT, turn_ref TEXT, prev_status TEXT, retracted_at REAL, retract_reason TEXT, topic TEXT, reviewed_at REAL);
CREATE TABLE memory_corrections (
  rule_id TEXT PRIMARY KEY, origin TEXT NOT NULL, topic TEXT, text TEXT NOT NULL DEFAULT '', claim_id TEXT, action TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE memory_evidence (
  claim_id TEXT NOT NULL, source_ref TEXT NOT NULL, origin TEXT NOT NULL, observed_at REAL NOT NULL, stance TEXT NOT NULL DEFAULT 'support',
  created_at REAL NOT NULL, PRIMARY KEY (claim_id, source_ref));
CREATE TABLE memory_forget_fence (message_id TEXT PRIMARY KEY, reason TEXT, created_at REAL NOT NULL DEFAULT ((julianday('now') - 2440587.5) * 86400.0));
CREATE VIRTUAL TABLE memory_fts USING fts5(ref, kind, text, tokenize='trigram');
CREATE TABLE memory_items (
  item_id TEXT PRIMARY KEY, text TEXT NOT NULL, source TEXT, created_at REAL NOT NULL,
  consolidated INTEGER NOT NULL DEFAULT 0, source_ref TEXT, observed_at REAL, kind TEXT);
CREATE TABLE message_reactions (
  message_id TEXT NOT NULL, by TEXT NOT NULL, emoji TEXT, emoji_key TEXT, noted_key TEXT, noted_emoji TEXT,
  session_id TEXT NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY(message_id, by));
CREATE TABLE messages (
  message_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL,
  content TEXT NOT NULL DEFAULT '', tool_calls TEXT, tool_call_id TEXT, name TEXT,
  reply_to TEXT, meta TEXT NOT NULL DEFAULT '{}', compacted INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, reply_target TEXT, updated_at REAL NOT NULL DEFAULT 0);
CREATE VIRTUAL TABLE messages_fts USING fts5(content, content='messages', content_rowid='rowid', tokenize='trigram');
CREATE TABLE nodes (
  node_id TEXT PRIMARY KEY, display_name TEXT, platform TEXT, commands TEXT NOT NULL DEFAULT '{}',
  registered_at REAL NOT NULL, last_seen_at REAL, permissions TEXT);
CREATE TABLE observation_fence (content_hash TEXT PRIMARY KEY, created_at REAL NOT NULL);
CREATE TABLE observations (
  id TEXT PRIMARY KEY, source TEXT NOT NULL, kind TEXT NOT NULL, observed_at REAL NOT NULL, text TEXT NOT NULL,
  entities TEXT NOT NULL DEFAULT '[]', raw_ref TEXT, device_id TEXT, content_hash TEXT NOT NULL UNIQUE,
  created_at REAL NOT NULL, ttl_until REAL, summarized_at REAL, event_class TEXT, event TEXT);
CREATE TABLE outbox (
  outbox_id TEXT PRIMARY KEY, recipient TEXT NOT NULL, channel TEXT, subject TEXT, body TEXT NOT NULL,
  approval_id TEXT, status TEXT NOT NULL DEFAULT 'queued', created_at REAL NOT NULL, via TEXT, session_id TEXT, external_id TEXT, error TEXT, sent_at REAL, meta TEXT);
CREATE TABLE pay_consents (
  consent_id TEXT PRIMARY KEY, session_id TEXT, app TEXT NOT NULL, facts TEXT NOT NULL, source TEXT NOT NULL, source_id TEXT NOT NULL,
  created_at REAL NOT NULL, expires_at REAL NOT NULL, taps TEXT NOT NULL DEFAULT '[]', revoked_at REAL);
CREATE TABLE pay_orders (
  order_id TEXT PRIMARY KEY, session_id TEXT, run_id TEXT NOT NULL, app TEXT NOT NULL, amount_minor INTEGER NOT NULL,
  facts TEXT NOT NULL, seen_at REAL NOT NULL, last_at REAL NOT NULL);
CREATE TABLE pending_remote_calls (
 rc_id TEXT PRIMARY KEY,tool_call_id TEXT NOT NULL,session_id TEXT NOT NULL,owner_epoch INTEGER NOT NULL,
 name TEXT NOT NULL,args TEXT NOT NULL,state TEXT NOT NULL,accepted_term INTEGER,after_seq INTEGER NOT NULL DEFAULT 0,
 result_json TEXT,result_message_id TEXT NOT NULL,created_at REAL NOT NULL);
CREATE TABLE people_same (
  pair_id TEXT PRIMARY KEY, kind TEXT NOT NULL DEFAULT 'person', a TEXT NOT NULL, b TEXT NOT NULL, state TEXT NOT NULL, made_by TEXT NOT NULL DEFAULT 'model',
  reason TEXT NOT NULL DEFAULT '', page TEXT NOT NULL DEFAULT '', extra TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE people_seen (
  name TEXT NOT NULL, kind TEXT NOT NULL, place TEXT NOT NULL DEFAULT '', n INTEGER NOT NULL DEFAULT 0, last_at REAL,
  PRIMARY KEY(name, kind, place));
CREATE TABLE phone_runs (
  run_id TEXT PRIMARY KEY, node_id TEXT NOT NULL, session_id TEXT NOT NULL, origin TEXT NOT NULL DEFAULT 'chat',
  goal TEXT NOT NULL, app TEXT, status TEXT NOT NULL DEFAULT 'running', outcome TEXT,
  step INTEGER NOT NULL DEFAULT 0, last TEXT, message TEXT,
  started_at REAL NOT NULL, updated_at REAL NOT NULL, ended_at REAL, token TEXT, params TEXT, told INTEGER NOT NULL DEFAULT 1);
CREATE TABLE presentations (
  presentation_id TEXT PRIMARY KEY, kind TEXT NOT NULL, data TEXT NOT NULL, session_id TEXT, message_id TEXT,
  state TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL, updated_at REAL NOT NULL DEFAULT 0, state_seq INTEGER NOT NULL DEFAULT 0);
CREATE TABLE proactive_exits (
  item_id TEXT PRIMARY KEY, exit TEXT NOT NULL, seen TEXT NOT NULL DEFAULT '', did TEXT NOT NULL DEFAULT '',
  button_label TEXT NOT NULL DEFAULT '', button_action TEXT NOT NULL DEFAULT '', dismiss_label TEXT, why TEXT NOT NULL DEFAULT '',
  topic TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT '', origin TEXT NOT NULL DEFAULT '', timely INTEGER NOT NULL DEFAULT 0,
  do TEXT NOT NULL DEFAULT '', work_id TEXT, artifact_id TEXT, goal_id TEXT, job_id TEXT, payload TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'new', held_reason TEXT, presentation_id TEXT, message_id TEXT, said TEXT,
  created_at REAL NOT NULL, delivered_at REAL, acted_at REAL, run_state TEXT, run_note TEXT, run_refs TEXT, updated_at REAL, side_session_id TEXT);
CREATE TABLE proactive_items (
  item_id TEXT PRIMARY KEY, source TEXT NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
  evidence TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'new', created_at REAL NOT NULL, artifact_id TEXT, urgency TEXT, valid_until REAL);
CREATE TABLE proactive_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, item_key TEXT, outcome TEXT NOT NULL, priority TEXT,
  reason TEXT, message_id TEXT, revisit_at REAL, created_at REAL NOT NULL, feedback TEXT, category TEXT, fp TEXT, fp_text TEXT);
CREATE TABLE proactive_offers (
  offer_id TEXT PRIMARY KEY, work_id TEXT, topic TEXT NOT NULL DEFAULT '', origin TEXT NOT NULL DEFAULT '', conversation TEXT NOT NULL DEFAULT '',
  actor TEXT NOT NULL DEFAULT '', app TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '', text TEXT NOT NULL, yes TEXT NOT NULL, no TEXT NOT NULL,
  do TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'new', hold_reason TEXT, release_at REAL,
  presentation_id TEXT, message_id TEXT, said TEXT, created_at REAL NOT NULL, delivered_at REAL, acted_at REAL);
CREATE TABLE proactive_plans (
  plan_id TEXT PRIMARY KEY, goal_id TEXT NOT NULL, session_id TEXT, origin_work_id TEXT NOT NULL,
  steps TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'running', created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE proactive_triggers (
  trigger_id TEXT PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL UNIQUE, origin TEXT NOT NULL DEFAULT '', subtype TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '', refs TEXT NOT NULL DEFAULT '[]', claim_hints TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'new', reason TEXT, work_id TEXT, attempts INTEGER NOT NULL DEFAULT 0, payload TEXT NOT NULL DEFAULT '{}',
  created_at REAL NOT NULL, handled_at REAL);
CREATE TABLE proactive_work (
  work_id TEXT PRIMARY KEY, trigger_id TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, origin TEXT NOT NULL DEFAULT '', topic TEXT NOT NULL DEFAULT '',
  fp TEXT, claim_ids TEXT NOT NULL DEFAULT '[]', brief TEXT NOT NULL DEFAULT '{}', commitment TEXT NOT NULL DEFAULT 'normal',
  status TEXT NOT NULL DEFAULT 'queued', artifact_ids TEXT NOT NULL DEFAULT '[]', goal_id TEXT, message_id TEXT,
  summary TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0, feedback TEXT,
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE proactive_work_cards (
  work_id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL, goal_id TEXT, title TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '',
  reason TEXT NOT NULL DEFAULT '', topic TEXT NOT NULL DEFAULT '', origin TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT '',
  source_context TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'new', presentation_id TEXT, session_id TEXT,
  source_work_id TEXT, created_at REAL NOT NULL, acted_at REAL);
CREATE TABLE proactive_work_runs (
  work_id TEXT PRIMARY KEY, ext INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'queued', trigger TEXT NOT NULL, claim_ids TEXT NOT NULL DEFAULT '[]',
  brief TEXT NOT NULL, claims TEXT NOT NULL DEFAULT '{}', fp TEXT, goal_id TEXT, artifact_id TEXT, summary TEXT, error TEXT, run_id TEXT,
  attempts INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, started_at REAL, finished_at REAL);
CREATE TABLE push_log (ts REAL NOT NULL, key TEXT NOT NULL, cls TEXT NOT NULL, alert INTEGER NOT NULL, event TEXT NOT NULL DEFAULT '', session_id TEXT NOT NULL DEFAULT '', ref TEXT NOT NULL DEFAULT '');
CREATE TABLE remote_approval_links (
 approval_id TEXT PRIMARY KEY,rc_id TEXT NOT NULL,decision_sent TEXT);
CREATE TABLE remote_approvals (
 approval_id TEXT PRIMARY KEY,origin_core TEXT NOT NULL,rc_id TEXT NOT NULL,row_json TEXT NOT NULL,
 decision TEXT,edited_payload TEXT,grant_json TEXT,created_at REAL NOT NULL);
CREATE TABLE remote_calls (
 origin_core TEXT NOT NULL,rc_id TEXT NOT NULL,args_sha256 TEXT NOT NULL,tool_call_id TEXT NOT NULL,
 session_id TEXT NOT NULL,owner_epoch INTEGER NOT NULL,name TEXT NOT NULL,
 state TEXT NOT NULL,term INTEGER NOT NULL,shadow_id TEXT NOT NULL,result_json TEXT,
 parent_message_id TEXT,result_message_id TEXT,adopted_epoch INTEGER,applied INTEGER NOT NULL DEFAULT 0,
 seq INTEGER NOT NULL DEFAULT 0,created_at REAL NOT NULL,finished_at REAL,
 PRIMARY KEY(origin_core,rc_id));
CREATE TABLE remote_outbox (
 origin_core TEXT NOT NULL,rc_id TEXT NOT NULL,seq INTEGER NOT NULL,kind TEXT NOT NULL,payload TEXT NOT NULL,
 created_at REAL NOT NULL,PRIMARY KEY(origin_core,rc_id,seq));
CREATE TABLE session_conflicts (
 origin_core TEXT NOT NULL, session_id TEXT NOT NULL, lseq INTEGER NOT NULL,
 epoch INTEGER NOT NULL, tbl TEXT NOT NULL, op TEXT NOT NULL, row_json TEXT NOT NULL,
 ts REAL NOT NULL, PRIMARY KEY(origin_core,session_id,lseq));
CREATE TABLE session_local_owner (
 session_id TEXT PRIMARY KEY, epoch INTEGER NOT NULL, lease_until REAL NOT NULL);
CREATE TABLE session_log (
 lseq INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, epoch INTEGER NOT NULL,
 tbl TEXT NOT NULL, op TEXT NOT NULL, row_json TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE session_log_ack (session_id TEXT PRIMARY KEY, upto INTEGER NOT NULL);
CREATE TABLE session_log_control (id INTEGER PRIMARY KEY CHECK(id=1), applying INTEGER NOT NULL DEFAULT 0);
CREATE TABLE session_owner (
 session_id TEXT PRIMARY KEY, owner TEXT NOT NULL, epoch INTEGER NOT NULL,
 lease_until REAL NOT NULL DEFAULT 0, uploaded_upto INTEGER NOT NULL DEFAULT 0);
CREATE TABLE session_push_receipts (
 origin_core TEXT NOT NULL, session_id TEXT NOT NULL, lseq INTEGER NOT NULL,
 epoch INTEGER NOT NULL, digest TEXT NOT NULL, outcome TEXT NOT NULL,
 PRIMARY KEY(origin_core,session_id,lseq));
CREATE TABLE sessions (
  session_id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT, parent_id TEXT,
  context TEXT NOT NULL DEFAULT '{}', summary TEXT NOT NULL DEFAULT '',
  pinned INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, depth INTEGER NOT NULL DEFAULT 0, seen_at REAL, manual_unread INTEGER NOT NULL DEFAULT 0, archived_at REAL, pinned_at REAL);
CREATE TABLE share_members (member_id TEXT PRIMARY KEY, share_id TEXT NOT NULL, device_id TEXT NOT NULL,
  joined_at REAL NOT NULL, kicked_at REAL, name TEXT NOT NULL DEFAULT '', left_at REAL, UNIQUE(share_id, device_id));
CREATE TABLE share_shares (share_id TEXT PRIMARY KEY, code_hash TEXT NOT NULL UNIQUE, code_hint TEXT NOT NULL,
  label TEXT NOT NULL DEFAULT '', pw TEXT, limits TEXT NOT NULL, created_at REAL NOT NULL, revoked_at REAL,
  mode TEXT NOT NULL DEFAULT 'quota', scope TEXT NOT NULL DEFAULT 'public', allow TEXT NOT NULL DEFAULT '[]', display_name TEXT NOT NULL DEFAULT '');
CREATE TABLE share_usage (member_id TEXT NOT NULL, day TEXT NOT NULL, prompt_tokens INTEGER NOT NULL DEFAULT 0,
  completion_tokens INTEGER NOT NULL DEFAULT 0, requests INTEGER NOT NULL DEFAULT 0, last_at REAL, cached_tokens INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(member_id, day));
CREATE TABLE subagents (
  agent_id TEXT PRIMARY KEY, parent_session_id TEXT NOT NULL, session_id TEXT NOT NULL, depth INTEGER NOT NULL,
  title TEXT, task TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'running', result TEXT, error TEXT,
  delivered INTEGER NOT NULL DEFAULT 0, model TEXT, created_at REAL NOT NULL, finished_at REAL);
CREATE TABLE task_runs (
  run_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, trigger TEXT NOT NULL, status TEXT NOT NULL,
  attempt INTEGER NOT NULL DEFAULT 1, scheduled_for REAL, started_at REAL, finished_at REAL,
  result TEXT, error TEXT, message_id TEXT);
CREATE TABLE tasks (
  job_id TEXT PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'agent',
  prompt TEXT NOT NULL DEFAULT '', schedule_key TEXT NOT NULL, timezone TEXT,
  next_run_at REAL, enabled INTEGER NOT NULL DEFAULT 1, is_heartbeat INTEGER NOT NULL DEFAULT 0,
  goal_id TEXT, acceptance_rules TEXT NOT NULL DEFAULT '[]', session_id TEXT,
  retry_count INTEGER NOT NULL DEFAULT 0, pending_trigger TEXT,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, paused_reason TEXT, streak_from REAL, done_when TEXT, until_at REAL, finish_requested TEXT, finished_reason TEXT, finished_at REAL, created_by TEXT, object_key TEXT, source TEXT, remind TEXT);
CREATE TABLE tell_requests (ref TEXT PRIMARY KEY, session_id TEXT NOT NULL DEFAULT '', message_id TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, told_at REAL);
CREATE TABLE todos (session_id TEXT PRIMARY KEY, items TEXT NOT NULL DEFAULT '[]', updated_at REAL NOT NULL);
CREATE TABLE units (
  unit_id TEXT PRIMARY KEY, edition_id TEXT NOT NULL, prompt_id TEXT NOT NULL, position INTEGER,
  kicker TEXT, title TEXT NOT NULL, body_md TEXT NOT NULL, sources TEXT NOT NULL DEFAULT '[]',
  why_did_i_see_this TEXT NOT NULL DEFAULT '', verify_hint TEXT NOT NULL DEFAULT '',
  category TEXT, origin TEXT NOT NULL DEFAULT 'generated', idea_id TEXT, reaction TEXT,
  seen_at REAL, dwell_ms INTEGER, discuss_count INTEGER NOT NULL DEFAULT 0,
  deleted INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, beat TEXT, stake_type TEXT, act_by TEXT, run_id TEXT, reacted_at REAL, reaction_read TEXT, attachment TEXT, review TEXT, artifact_id TEXT, source_session_id TEXT, source_message_id TEXT, source_presentation_id TEXT, output_source TEXT, card_kind TEXT, summary TEXT, points TEXT);
CREATE VIRTUAL TABLE units_fts USING fts5(title, body_md, content='units', content_rowid='rowid', tokenize='trigram');
CREATE TABLE uploads (
  file_id TEXT PRIMARY KEY, session_id TEXT, name TEXT NOT NULL, mime TEXT NOT NULL, size INTEGER NOT NULL,
  path TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, model TEXT,
  prompt_tokens INTEGER, completion_tokens INTEGER, ts REAL, source TEXT, source_id TEXT, origin TEXT, status TEXT, estimated INTEGER, redo_of INTEGER, tier INTEGER, bg INTEGER, run_ref TEXT, peer TEXT);
CREATE TABLE wf_runs (
  run_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, name TEXT NOT NULL, script_sha TEXT NOT NULL, script_path TEXT NOT NULL,
  args TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'pending', result TEXT, error TEXT, resumed_from TEXT,
  created_at REAL NOT NULL, started_at REAL, ended_at REAL, agents_total INTEGER NOT NULL DEFAULT 0, agents_done INTEGER NOT NULL DEFAULT 0,
  saved INTEGER NOT NULL DEFAULT 0, phase TEXT, meta TEXT NOT NULL DEFAULT '{}', agents_estimate INTEGER, approval_id TEXT, presentation_id TEXT);
CREATE TABLE wf_steps (
  step_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, seq INTEGER NOT NULL, phase TEXT, label TEXT, cache_key TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', subagent_id TEXT, session_id TEXT, output TEXT, error TEXT, started_at REAL, ended_at REAL,
  cached INTEGER NOT NULL DEFAULT 0);
CREATE TABLE work_links (
  child_kind TEXT NOT NULL, child_id TEXT NOT NULL, parent_id TEXT NOT NULL DEFAULT '', basis TEXT NOT NULL DEFAULT 'model',
  evidence TEXT NOT NULL DEFAULT '{}', main INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, ended_at REAL,
  PRIMARY KEY(child_kind, child_id, parent_id));
CREATE TABLE work_nodes (
  node_id TEXT PRIMARY KEY, name TEXT NOT NULL, aliases TEXT NOT NULL DEFAULT '[]', what TEXT NOT NULL DEFAULT '', name_from TEXT NOT NULL DEFAULT '',
  made_by TEXT NOT NULL DEFAULT 'model', status TEXT NOT NULL DEFAULT 'active', merged_into TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE workflow_runs (
  run_id TEXT PRIMARY KEY, workflow TEXT NOT NULL, trigger TEXT, status TEXT NOT NULL DEFAULT 'running', outcome TEXT,
  summary TEXT, started_at REAL NOT NULL, finished_at REAL);
CREATE TABLE workflow_steps (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, step TEXT NOT NULL, kind TEXT NOT NULL, model TEXT,
  status TEXT NOT NULL, output TEXT, error TEXT, started_at REAL NOT NULL, finished_at REAL);
CREATE INDEX ix_agent_ingest_files_src ON agent_ingest_files(source_id, mtime);
CREATE INDEX ix_bg_procs_status ON bg_procs(status);
CREATE INDEX ix_channels_messages_sent ON channels_messages(sent_at);
CREATE INDEX ix_comm_pair ON comm_deliveries(from_session, to_session, created_at);
CREATE INDEX ix_comm_to ON comm_deliveries(to_session, status, created_at);
CREATE INDEX ix_events_session ON events(session_id) WHERE session_id IS NOT NULL;
CREATE INDEX ix_events_type ON events(type);
CREATE INDEX ix_gen_state ON gen_cards(state, created_at);
CREATE INDEX ix_goal_loop_runs ON goal_loop_runs(goal_id, started_at);
CREATE INDEX ix_group_deliveries_group ON group_deliveries(group_id, started_at);
CREATE INDEX ix_harvest_state ON harvest_items(state, fetched_at);
CREATE INDEX ix_history_candidates ON history_candidates(status, last_at);
CREATE INDEX ix_hook_runs ON hook_runs(hook_id, started_at);
CREATE INDEX ix_ideas_dedup ON ideas(dedup_key);
CREATE INDEX ix_inspiration_runs_catalog ON inspiration_runs(catalog_id, created_at);
CREATE INDEX ix_login_events_at ON login_events(at);
CREATE INDEX ix_memory_changes_at ON memory_changes(created_at);
CREATE INDEX ix_messages_session ON messages(session_id, created_at);
CREATE INDEX ix_messages_user_at ON messages(created_at) WHERE role='user';
CREATE INDEX ix_observations_created ON observations(created_at);
CREATE INDEX ix_observations_pending ON observations(summarized_at);
CREATE INDEX ix_observations_source ON observations(source, observed_at);
CREATE INDEX ix_observations_transcript ON observations(raw_ref) WHERE kind='agent.transcript';
CREATE INDEX ix_observations_ttl ON observations(ttl_until);
CREATE INDEX ix_observations_visit_ref ON observations(source, raw_ref) WHERE kind='browser.visit';
CREATE INDEX ix_pay_consents_session ON pay_consents(session_id, created_at);
CREATE INDEX ix_pay_orders_session ON pay_orders(session_id, seen_at);
CREATE INDEX ix_phone_runs_status ON phone_runs(status);
CREATE INDEX ix_proactive_exits_msg ON proactive_exits(message_id);
CREATE INDEX ix_proactive_exits_status ON proactive_exits(status, exit, created_at);
CREATE INDEX ix_proactive_offers_msg ON proactive_offers(message_id);
CREATE INDEX ix_proactive_offers_status ON proactive_offers(status, release_at);
CREATE INDEX ix_proactive_plans_goal ON proactive_plans(goal_id, created_at);
CREATE INDEX ix_proactive_triggers_status ON proactive_triggers(status, created_at);
CREATE INDEX ix_proactive_work_cards_artifact ON proactive_work_cards(artifact_id);
CREATE INDEX ix_proactive_work_cards_goal ON proactive_work_cards(goal_id, created_at);
CREATE INDEX ix_proactive_work_runs_status ON proactive_work_runs(status, created_at);
CREATE INDEX ix_proactive_work_status ON proactive_work(status, created_at);
CREATE INDEX ix_push_log_key ON push_log(key);
CREATE INDEX ix_reactions_session ON message_reactions(session_id);
CREATE INDEX ix_runs_job ON task_runs(job_id, started_at);
CREATE INDEX ix_session_log_pending ON session_log(session_id,lseq);
CREATE INDEX ix_usage_ts ON usage(ts);
CREATE INDEX ix_wf_runs_created ON wf_runs(created_at);
CREATE INDEX ix_wf_steps_run ON wf_steps(run_id, seq);
CREATE INDEX ix_work_links_parent ON work_links(parent_id);
CREATE TRIGGER goals_fts_ad AFTER DELETE ON goals BEGIN
  INSERT INTO goals_fts(goals_fts, rowid, title, summary, description) VALUES ('delete', old.rowid, old.title, old.summary, old.description); END;
CREATE TRIGGER goals_fts_ai AFTER INSERT ON goals BEGIN
  INSERT INTO goals_fts(rowid, title, summary, description) VALUES (new.rowid, new.title, new.summary, new.description); END;
CREATE TRIGGER goals_fts_au AFTER UPDATE OF title, summary, description ON goals BEGIN
  INSERT INTO goals_fts(goals_fts, rowid, title, summary, description) VALUES ('delete', old.rowid, old.title, old.summary, old.description);
  INSERT INTO goals_fts(rowid, title, summary, description) VALUES (new.rowid, new.title, new.summary, new.description); END;
CREATE TRIGGER hybrid_messages_insert AFTER INSERT ON messages WHEN NEW.updated_at=0 BEGIN UPDATE messages SET updated_at=NEW.created_at WHERE rowid=NEW.rowid; END;
CREATE TRIGGER hybrid_messages_updated AFTER UPDATE OF content,meta,compacted ON messages WHEN NEW.updated_at=OLD.updated_at BEGIN UPDATE messages SET updated_at=(julianday('now')-2440587.5)*86400 WHERE rowid=NEW.rowid; END;
CREATE TRIGGER hybrid_presentation_state AFTER UPDATE OF state ON presentations WHEN NEW.state_seq=OLD.state_seq AND NEW.state!=OLD.state BEGIN UPDATE presentations SET state_seq=OLD.state_seq+1 WHERE presentation_id=NEW.presentation_id; END;
CREATE TRIGGER hybrid_presentations_insert AFTER INSERT ON presentations WHEN NEW.updated_at=0 BEGIN UPDATE presentations SET updated_at=NEW.created_at WHERE rowid=NEW.rowid; END;
CREATE TRIGGER hybrid_presentations_updated AFTER UPDATE OF data,state,message_id ON presentations WHEN NEW.updated_at=OLD.updated_at BEGIN UPDATE presentations SET updated_at=(julianday('now')-2440587.5)*86400 WHERE rowid=NEW.rowid; END;
CREATE TRIGGER ideas_fts_ad AFTER DELETE ON ideas BEGIN
  INSERT INTO ideas_fts(ideas_fts, rowid, title, summary, rationale) VALUES ('delete', old.rowid, old.title, old.summary, old.rationale); END;
CREATE TRIGGER ideas_fts_ai AFTER INSERT ON ideas BEGIN
  INSERT INTO ideas_fts(rowid, title, summary, rationale) VALUES (new.rowid, new.title, new.summary, new.rationale); END;
CREATE TRIGGER ideas_fts_au AFTER UPDATE OF title, summary, rationale ON ideas BEGIN
  INSERT INTO ideas_fts(ideas_fts, rowid, title, summary, rationale) VALUES ('delete', old.rowid, old.title, old.summary, old.rationale);
  INSERT INTO ideas_fts(rowid, title, summary, rationale) VALUES (new.rowid, new.title, new.summary, new.rationale); END;
CREATE TRIGGER messages_fts_ad AFTER DELETE ON messages BEGIN
  INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.rowid, old.content); END;
CREATE TRIGGER messages_fts_ai AFTER INSERT ON messages BEGIN
  INSERT INTO messages_fts(rowid, content) VALUES (new.rowid, new.content); END;
CREATE TRIGGER messages_fts_au AFTER UPDATE OF content ON messages BEGIN
  INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.rowid, old.content);
  INSERT INTO messages_fts(rowid, content) VALUES (new.rowid, new.content); END;
CREATE TRIGGER "session_capture_d_approvals" AFTER DELETE ON "approvals" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=OLD."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT OLD."session_id",epoch,'approvals','delete',json_object('old',json_object('approval_id',CASE WHEN typeof(OLD."approval_id")='text' THEN OLD."approval_id"||'' ELSE OLD."approval_id" END,'tool',CASE WHEN typeof(OLD."tool")='text' THEN OLD."tool"||'' ELSE OLD."tool" END,'payload',CASE WHEN typeof(OLD."payload")='text' THEN OLD."payload"||'' ELSE OLD."payload" END,'scope',CASE WHEN typeof(OLD."scope")='text' THEN OLD."scope"||'' ELSE OLD."scope" END,'origin',CASE WHEN typeof(OLD."origin")='text' THEN OLD."origin"||'' ELSE OLD."origin" END,'session_id',CASE WHEN typeof(OLD."session_id")='text' THEN OLD."session_id"||'' ELSE OLD."session_id" END,'status',CASE WHEN typeof(OLD."status")='text' THEN OLD."status"||'' ELSE OLD."status" END,'decision',CASE WHEN typeof(OLD."decision")='text' THEN OLD."decision"||'' ELSE OLD."decision" END,'edited_payload',CASE WHEN typeof(OLD."edited_payload")='text' THEN OLD."edited_payload"||'' ELSE OLD."edited_payload" END,'reason',CASE WHEN typeof(OLD."reason")='text' THEN OLD."reason"||'' ELSE OLD."reason" END,'created_at',CASE WHEN typeof(OLD."created_at")='text' THEN OLD."created_at"||'' ELSE OLD."created_at" END,'decided_at',CASE WHEN typeof(OLD."decided_at")='text' THEN OLD."decided_at"||'' ELSE OLD."decided_at" END,'card',CASE WHEN typeof(OLD."card")='text' THEN OLD."card"||'' ELSE OLD."card" END,'message_id',CASE WHEN typeof(OLD."message_id")='text' THEN OLD."message_id"||'' ELSE OLD."message_id" END,'job_id',CASE WHEN typeof(OLD."job_id")='text' THEN OLD."job_id"||'' ELSE OLD."job_id" END,'idea_id',CASE WHEN typeof(OLD."idea_id")='text' THEN OLD."idea_id"||'' ELSE OLD."idea_id" END,'turn_id',CASE WHEN typeof(OLD."turn_id")='text' THEN OLD."turn_id"||'' ELSE OLD."turn_id" END,'audit',CASE WHEN typeof(OLD."audit")='text' THEN OLD."audit"||'' ELSE OLD."audit" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=OLD."session_id"; END;
CREATE TRIGGER "session_capture_d_compactions" AFTER DELETE ON "compactions" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=OLD."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT OLD."session_id",epoch,'compactions','delete',json_object('old',json_object('compaction_id',CASE WHEN typeof(OLD."compaction_id")='text' THEN OLD."compaction_id"||'' ELSE OLD."compaction_id" END,'session_id',CASE WHEN typeof(OLD."session_id")='text' THEN OLD."session_id"||'' ELSE OLD."session_id" END,'first_message_id',CASE WHEN typeof(OLD."first_message_id")='text' THEN OLD."first_message_id"||'' ELSE OLD."first_message_id" END,'last_message_id',CASE WHEN typeof(OLD."last_message_id")='text' THEN OLD."last_message_id"||'' ELSE OLD."last_message_id" END,'replaced',CASE WHEN typeof(OLD."replaced")='text' THEN OLD."replaced"||'' ELSE OLD."replaced" END,'summary_message_id',CASE WHEN typeof(OLD."summary_message_id")='text' THEN OLD."summary_message_id"||'' ELSE OLD."summary_message_id" END,'summary_text',CASE WHEN typeof(OLD."summary_text")='text' THEN OLD."summary_text"||'' ELSE OLD."summary_text" END,'flushed',CASE WHEN typeof(OLD."flushed")='text' THEN OLD."flushed"||'' ELSE OLD."flushed" END,'model',CASE WHEN typeof(OLD."model")='text' THEN OLD."model"||'' ELSE OLD."model" END,'created_at',CASE WHEN typeof(OLD."created_at")='text' THEN OLD."created_at"||'' ELSE OLD."created_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=OLD."session_id"; END;
CREATE TRIGGER "session_capture_d_message_reactions" AFTER DELETE ON "message_reactions" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=OLD."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT OLD."session_id",epoch,'message_reactions','delete',json_object('old',json_object('message_id',CASE WHEN typeof(OLD."message_id")='text' THEN OLD."message_id"||'' ELSE OLD."message_id" END,'by',CASE WHEN typeof(OLD."by")='text' THEN OLD."by"||'' ELSE OLD."by" END,'emoji',CASE WHEN typeof(OLD."emoji")='text' THEN OLD."emoji"||'' ELSE OLD."emoji" END,'emoji_key',CASE WHEN typeof(OLD."emoji_key")='text' THEN OLD."emoji_key"||'' ELSE OLD."emoji_key" END,'noted_key',CASE WHEN typeof(OLD."noted_key")='text' THEN OLD."noted_key"||'' ELSE OLD."noted_key" END,'noted_emoji',CASE WHEN typeof(OLD."noted_emoji")='text' THEN OLD."noted_emoji"||'' ELSE OLD."noted_emoji" END,'session_id',CASE WHEN typeof(OLD."session_id")='text' THEN OLD."session_id"||'' ELSE OLD."session_id" END,'updated_at',CASE WHEN typeof(OLD."updated_at")='text' THEN OLD."updated_at"||'' ELSE OLD."updated_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=OLD."session_id"; END;
CREATE TRIGGER "session_capture_d_messages" AFTER DELETE ON "messages" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=OLD."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT OLD."session_id",epoch,'messages','delete',json_object('old',json_object('message_id',CASE WHEN typeof(OLD."message_id")='text' THEN OLD."message_id"||'' ELSE OLD."message_id" END,'session_id',CASE WHEN typeof(OLD."session_id")='text' THEN OLD."session_id"||'' ELSE OLD."session_id" END,'role',CASE WHEN typeof(OLD."role")='text' THEN OLD."role"||'' ELSE OLD."role" END,'content',CASE WHEN typeof(OLD."content")='text' THEN OLD."content"||'' ELSE OLD."content" END,'tool_calls',CASE WHEN typeof(OLD."tool_calls")='text' THEN OLD."tool_calls"||'' ELSE OLD."tool_calls" END,'tool_call_id',CASE WHEN typeof(OLD."tool_call_id")='text' THEN OLD."tool_call_id"||'' ELSE OLD."tool_call_id" END,'name',CASE WHEN typeof(OLD."name")='text' THEN OLD."name"||'' ELSE OLD."name" END,'reply_to',CASE WHEN typeof(OLD."reply_to")='text' THEN OLD."reply_to"||'' ELSE OLD."reply_to" END,'meta',CASE WHEN typeof(OLD."meta")='text' THEN OLD."meta"||'' ELSE OLD."meta" END,'compacted',CASE WHEN typeof(OLD."compacted")='text' THEN OLD."compacted"||'' ELSE OLD."compacted" END,'created_at',CASE WHEN typeof(OLD."created_at")='text' THEN OLD."created_at"||'' ELSE OLD."created_at" END,'reply_target',CASE WHEN typeof(OLD."reply_target")='text' THEN OLD."reply_target"||'' ELSE OLD."reply_target" END,'updated_at',CASE WHEN typeof(OLD."updated_at")='text' THEN OLD."updated_at"||'' ELSE OLD."updated_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=OLD."session_id"; END;
CREATE TRIGGER "session_capture_d_presentations" AFTER DELETE ON "presentations" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=OLD."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT OLD."session_id",epoch,'presentations','delete',json_object('old',json_object('presentation_id',CASE WHEN typeof(OLD."presentation_id")='text' THEN OLD."presentation_id"||'' ELSE OLD."presentation_id" END,'kind',CASE WHEN typeof(OLD."kind")='text' THEN OLD."kind"||'' ELSE OLD."kind" END,'data',CASE WHEN typeof(OLD."data")='text' THEN OLD."data"||'' ELSE OLD."data" END,'session_id',CASE WHEN typeof(OLD."session_id")='text' THEN OLD."session_id"||'' ELSE OLD."session_id" END,'message_id',CASE WHEN typeof(OLD."message_id")='text' THEN OLD."message_id"||'' ELSE OLD."message_id" END,'state',CASE WHEN typeof(OLD."state")='text' THEN OLD."state"||'' ELSE OLD."state" END,'created_at',CASE WHEN typeof(OLD."created_at")='text' THEN OLD."created_at"||'' ELSE OLD."created_at" END,'updated_at',CASE WHEN typeof(OLD."updated_at")='text' THEN OLD."updated_at"||'' ELSE OLD."updated_at" END,'state_seq',CASE WHEN typeof(OLD."state_seq")='text' THEN OLD."state_seq"||'' ELSE OLD."state_seq" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=OLD."session_id"; END;
CREATE TRIGGER "session_capture_d_sessions" AFTER DELETE ON "sessions" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=OLD."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT OLD."session_id",epoch,'sessions','delete',json_object('old',json_object('session_id',CASE WHEN typeof(OLD."session_id")='text' THEN OLD."session_id"||'' ELSE OLD."session_id" END,'kind',CASE WHEN typeof(OLD."kind")='text' THEN OLD."kind"||'' ELSE OLD."kind" END,'title',CASE WHEN typeof(OLD."title")='text' THEN OLD."title"||'' ELSE OLD."title" END,'parent_id',CASE WHEN typeof(OLD."parent_id")='text' THEN OLD."parent_id"||'' ELSE OLD."parent_id" END,'context',CASE WHEN typeof(OLD."context")='text' THEN OLD."context"||'' ELSE OLD."context" END,'summary',CASE WHEN typeof(OLD."summary")='text' THEN OLD."summary"||'' ELSE OLD."summary" END,'pinned',CASE WHEN typeof(OLD."pinned")='text' THEN OLD."pinned"||'' ELSE OLD."pinned" END,'archived',CASE WHEN typeof(OLD."archived")='text' THEN OLD."archived"||'' ELSE OLD."archived" END,'created_at',CASE WHEN typeof(OLD."created_at")='text' THEN OLD."created_at"||'' ELSE OLD."created_at" END,'updated_at',CASE WHEN typeof(OLD."updated_at")='text' THEN OLD."updated_at"||'' ELSE OLD."updated_at" END,'depth',CASE WHEN typeof(OLD."depth")='text' THEN OLD."depth"||'' ELSE OLD."depth" END,'seen_at',CASE WHEN typeof(OLD."seen_at")='text' THEN OLD."seen_at"||'' ELSE OLD."seen_at" END,'manual_unread',CASE WHEN typeof(OLD."manual_unread")='text' THEN OLD."manual_unread"||'' ELSE OLD."manual_unread" END,'archived_at',CASE WHEN typeof(OLD."archived_at")='text' THEN OLD."archived_at"||'' ELSE OLD."archived_at" END,'pinned_at',CASE WHEN typeof(OLD."pinned_at")='text' THEN OLD."pinned_at"||'' ELSE OLD."pinned_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=OLD."session_id"; END;
CREATE TRIGGER "session_capture_d_subagents" AFTER DELETE ON "subagents" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=OLD."parent_session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT OLD."parent_session_id",epoch,'subagents','delete',json_object('old',json_object('agent_id',CASE WHEN typeof(OLD."agent_id")='text' THEN OLD."agent_id"||'' ELSE OLD."agent_id" END,'parent_session_id',CASE WHEN typeof(OLD."parent_session_id")='text' THEN OLD."parent_session_id"||'' ELSE OLD."parent_session_id" END,'session_id',CASE WHEN typeof(OLD."session_id")='text' THEN OLD."session_id"||'' ELSE OLD."session_id" END,'depth',CASE WHEN typeof(OLD."depth")='text' THEN OLD."depth"||'' ELSE OLD."depth" END,'title',CASE WHEN typeof(OLD."title")='text' THEN OLD."title"||'' ELSE OLD."title" END,'task',CASE WHEN typeof(OLD."task")='text' THEN OLD."task"||'' ELSE OLD."task" END,'status',CASE WHEN typeof(OLD."status")='text' THEN OLD."status"||'' ELSE OLD."status" END,'result',CASE WHEN typeof(OLD."result")='text' THEN OLD."result"||'' ELSE OLD."result" END,'error',CASE WHEN typeof(OLD."error")='text' THEN OLD."error"||'' ELSE OLD."error" END,'delivered',CASE WHEN typeof(OLD."delivered")='text' THEN OLD."delivered"||'' ELSE OLD."delivered" END,'model',CASE WHEN typeof(OLD."model")='text' THEN OLD."model"||'' ELSE OLD."model" END,'created_at',CASE WHEN typeof(OLD."created_at")='text' THEN OLD."created_at"||'' ELSE OLD."created_at" END,'finished_at',CASE WHEN typeof(OLD."finished_at")='text' THEN OLD."finished_at"||'' ELSE OLD."finished_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=OLD."parent_session_id"; END;
CREATE TRIGGER "session_capture_d_todos" AFTER DELETE ON "todos" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=OLD."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT OLD."session_id",epoch,'todos','delete',json_object('old',json_object('session_id',CASE WHEN typeof(OLD."session_id")='text' THEN OLD."session_id"||'' ELSE OLD."session_id" END,'items',CASE WHEN typeof(OLD."items")='text' THEN OLD."items"||'' ELSE OLD."items" END,'updated_at',CASE WHEN typeof(OLD."updated_at")='text' THEN OLD."updated_at"||'' ELSE OLD."updated_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=OLD."session_id"; END;
CREATE TRIGGER "session_capture_d_uploads" AFTER DELETE ON "uploads" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=OLD."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT OLD."session_id",epoch,'uploads','delete',json_object('old',json_object('file_id',CASE WHEN typeof(OLD."file_id")='text' THEN OLD."file_id"||'' ELSE OLD."file_id" END,'session_id',CASE WHEN typeof(OLD."session_id")='text' THEN OLD."session_id"||'' ELSE OLD."session_id" END,'name',CASE WHEN typeof(OLD."name")='text' THEN OLD."name"||'' ELSE OLD."name" END,'mime',CASE WHEN typeof(OLD."mime")='text' THEN OLD."mime"||'' ELSE OLD."mime" END,'size',CASE WHEN typeof(OLD."size")='text' THEN OLD."size"||'' ELSE OLD."size" END,'path',CASE WHEN typeof(OLD."path")='text' THEN OLD."path"||'' ELSE OLD."path" END,'created_at',CASE WHEN typeof(OLD."created_at")='text' THEN OLD."created_at"||'' ELSE OLD."created_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=OLD."session_id"; END;
CREATE TRIGGER "session_capture_d_usage" AFTER DELETE ON "usage" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=OLD."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT OLD."session_id",epoch,'usage','delete',json_object('old',json_object('id',CASE WHEN typeof(OLD."id")='text' THEN OLD."id"||'' ELSE OLD."id" END,'session_id',CASE WHEN typeof(OLD."session_id")='text' THEN OLD."session_id"||'' ELSE OLD."session_id" END,'role',CASE WHEN typeof(OLD."role")='text' THEN OLD."role"||'' ELSE OLD."role" END,'model',CASE WHEN typeof(OLD."model")='text' THEN OLD."model"||'' ELSE OLD."model" END,'prompt_tokens',CASE WHEN typeof(OLD."prompt_tokens")='text' THEN OLD."prompt_tokens"||'' ELSE OLD."prompt_tokens" END,'completion_tokens',CASE WHEN typeof(OLD."completion_tokens")='text' THEN OLD."completion_tokens"||'' ELSE OLD."completion_tokens" END,'ts',CASE WHEN typeof(OLD."ts")='text' THEN OLD."ts"||'' ELSE OLD."ts" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=OLD."session_id"; END;
CREATE TRIGGER "session_capture_i_approvals" AFTER INSERT ON "approvals" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."session_id",epoch,'approvals','upsert',json_object('row',json_object('approval_id',CASE WHEN typeof(NEW."approval_id")='text' THEN NEW."approval_id"||'' ELSE NEW."approval_id" END,'tool',CASE WHEN typeof(NEW."tool")='text' THEN NEW."tool"||'' ELSE NEW."tool" END,'payload',CASE WHEN typeof(NEW."payload")='text' THEN NEW."payload"||'' ELSE NEW."payload" END,'scope',CASE WHEN typeof(NEW."scope")='text' THEN NEW."scope"||'' ELSE NEW."scope" END,'origin',CASE WHEN typeof(NEW."origin")='text' THEN NEW."origin"||'' ELSE NEW."origin" END,'session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'status',CASE WHEN typeof(NEW."status")='text' THEN NEW."status"||'' ELSE NEW."status" END,'decision',CASE WHEN typeof(NEW."decision")='text' THEN NEW."decision"||'' ELSE NEW."decision" END,'edited_payload',CASE WHEN typeof(NEW."edited_payload")='text' THEN NEW."edited_payload"||'' ELSE NEW."edited_payload" END,'reason',CASE WHEN typeof(NEW."reason")='text' THEN NEW."reason"||'' ELSE NEW."reason" END,'created_at',CASE WHEN typeof(NEW."created_at")='text' THEN NEW."created_at"||'' ELSE NEW."created_at" END,'decided_at',CASE WHEN typeof(NEW."decided_at")='text' THEN NEW."decided_at"||'' ELSE NEW."decided_at" END,'card',CASE WHEN typeof(NEW."card")='text' THEN NEW."card"||'' ELSE NEW."card" END,'message_id',CASE WHEN typeof(NEW."message_id")='text' THEN NEW."message_id"||'' ELSE NEW."message_id" END,'job_id',CASE WHEN typeof(NEW."job_id")='text' THEN NEW."job_id"||'' ELSE NEW."job_id" END,'idea_id',CASE WHEN typeof(NEW."idea_id")='text' THEN NEW."idea_id"||'' ELSE NEW."idea_id" END,'turn_id',CASE WHEN typeof(NEW."turn_id")='text' THEN NEW."turn_id"||'' ELSE NEW."turn_id" END,'audit',CASE WHEN typeof(NEW."audit")='text' THEN NEW."audit"||'' ELSE NEW."audit" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."session_id"; END;
CREATE TRIGGER "session_capture_i_compactions" AFTER INSERT ON "compactions" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."session_id",epoch,'compactions','upsert',json_object('row',json_object('compaction_id',CASE WHEN typeof(NEW."compaction_id")='text' THEN NEW."compaction_id"||'' ELSE NEW."compaction_id" END,'session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'first_message_id',CASE WHEN typeof(NEW."first_message_id")='text' THEN NEW."first_message_id"||'' ELSE NEW."first_message_id" END,'last_message_id',CASE WHEN typeof(NEW."last_message_id")='text' THEN NEW."last_message_id"||'' ELSE NEW."last_message_id" END,'replaced',CASE WHEN typeof(NEW."replaced")='text' THEN NEW."replaced"||'' ELSE NEW."replaced" END,'summary_message_id',CASE WHEN typeof(NEW."summary_message_id")='text' THEN NEW."summary_message_id"||'' ELSE NEW."summary_message_id" END,'summary_text',CASE WHEN typeof(NEW."summary_text")='text' THEN NEW."summary_text"||'' ELSE NEW."summary_text" END,'flushed',CASE WHEN typeof(NEW."flushed")='text' THEN NEW."flushed"||'' ELSE NEW."flushed" END,'model',CASE WHEN typeof(NEW."model")='text' THEN NEW."model"||'' ELSE NEW."model" END,'created_at',CASE WHEN typeof(NEW."created_at")='text' THEN NEW."created_at"||'' ELSE NEW."created_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."session_id"; END;
CREATE TRIGGER "session_capture_i_message_reactions" AFTER INSERT ON "message_reactions" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."session_id",epoch,'message_reactions','upsert',json_object('row',json_object('message_id',CASE WHEN typeof(NEW."message_id")='text' THEN NEW."message_id"||'' ELSE NEW."message_id" END,'by',CASE WHEN typeof(NEW."by")='text' THEN NEW."by"||'' ELSE NEW."by" END,'emoji',CASE WHEN typeof(NEW."emoji")='text' THEN NEW."emoji"||'' ELSE NEW."emoji" END,'emoji_key',CASE WHEN typeof(NEW."emoji_key")='text' THEN NEW."emoji_key"||'' ELSE NEW."emoji_key" END,'noted_key',CASE WHEN typeof(NEW."noted_key")='text' THEN NEW."noted_key"||'' ELSE NEW."noted_key" END,'noted_emoji',CASE WHEN typeof(NEW."noted_emoji")='text' THEN NEW."noted_emoji"||'' ELSE NEW."noted_emoji" END,'session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'updated_at',CASE WHEN typeof(NEW."updated_at")='text' THEN NEW."updated_at"||'' ELSE NEW."updated_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."session_id"; END;
CREATE TRIGGER "session_capture_i_messages" AFTER INSERT ON "messages" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."session_id",epoch,'messages','upsert',json_object('row',json_object('message_id',CASE WHEN typeof(NEW."message_id")='text' THEN NEW."message_id"||'' ELSE NEW."message_id" END,'session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'role',CASE WHEN typeof(NEW."role")='text' THEN NEW."role"||'' ELSE NEW."role" END,'content',CASE WHEN typeof(NEW."content")='text' THEN NEW."content"||'' ELSE NEW."content" END,'tool_calls',CASE WHEN typeof(NEW."tool_calls")='text' THEN NEW."tool_calls"||'' ELSE NEW."tool_calls" END,'tool_call_id',CASE WHEN typeof(NEW."tool_call_id")='text' THEN NEW."tool_call_id"||'' ELSE NEW."tool_call_id" END,'name',CASE WHEN typeof(NEW."name")='text' THEN NEW."name"||'' ELSE NEW."name" END,'reply_to',CASE WHEN typeof(NEW."reply_to")='text' THEN NEW."reply_to"||'' ELSE NEW."reply_to" END,'meta',CASE WHEN typeof(NEW."meta")='text' THEN NEW."meta"||'' ELSE NEW."meta" END,'compacted',CASE WHEN typeof(NEW."compacted")='text' THEN NEW."compacted"||'' ELSE NEW."compacted" END,'created_at',CASE WHEN typeof(NEW."created_at")='text' THEN NEW."created_at"||'' ELSE NEW."created_at" END,'reply_target',CASE WHEN typeof(NEW."reply_target")='text' THEN NEW."reply_target"||'' ELSE NEW."reply_target" END,'updated_at',CASE WHEN typeof(NEW."updated_at")='text' THEN NEW."updated_at"||'' ELSE NEW."updated_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."session_id"; END;
CREATE TRIGGER "session_capture_i_presentations" AFTER INSERT ON "presentations" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."session_id",epoch,'presentations','upsert',json_object('row',json_object('presentation_id',CASE WHEN typeof(NEW."presentation_id")='text' THEN NEW."presentation_id"||'' ELSE NEW."presentation_id" END,'kind',CASE WHEN typeof(NEW."kind")='text' THEN NEW."kind"||'' ELSE NEW."kind" END,'data',CASE WHEN typeof(NEW."data")='text' THEN NEW."data"||'' ELSE NEW."data" END,'session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'message_id',CASE WHEN typeof(NEW."message_id")='text' THEN NEW."message_id"||'' ELSE NEW."message_id" END,'state',CASE WHEN typeof(NEW."state")='text' THEN NEW."state"||'' ELSE NEW."state" END,'created_at',CASE WHEN typeof(NEW."created_at")='text' THEN NEW."created_at"||'' ELSE NEW."created_at" END,'updated_at',CASE WHEN typeof(NEW."updated_at")='text' THEN NEW."updated_at"||'' ELSE NEW."updated_at" END,'state_seq',CASE WHEN typeof(NEW."state_seq")='text' THEN NEW."state_seq"||'' ELSE NEW."state_seq" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."session_id"; END;
CREATE TRIGGER "session_capture_i_sessions" AFTER INSERT ON "sessions" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."session_id",epoch,'sessions','upsert',json_object('row',json_object('session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'kind',CASE WHEN typeof(NEW."kind")='text' THEN NEW."kind"||'' ELSE NEW."kind" END,'title',CASE WHEN typeof(NEW."title")='text' THEN NEW."title"||'' ELSE NEW."title" END,'parent_id',CASE WHEN typeof(NEW."parent_id")='text' THEN NEW."parent_id"||'' ELSE NEW."parent_id" END,'context',CASE WHEN typeof(NEW."context")='text' THEN NEW."context"||'' ELSE NEW."context" END,'summary',CASE WHEN typeof(NEW."summary")='text' THEN NEW."summary"||'' ELSE NEW."summary" END,'pinned',CASE WHEN typeof(NEW."pinned")='text' THEN NEW."pinned"||'' ELSE NEW."pinned" END,'archived',CASE WHEN typeof(NEW."archived")='text' THEN NEW."archived"||'' ELSE NEW."archived" END,'created_at',CASE WHEN typeof(NEW."created_at")='text' THEN NEW."created_at"||'' ELSE NEW."created_at" END,'updated_at',CASE WHEN typeof(NEW."updated_at")='text' THEN NEW."updated_at"||'' ELSE NEW."updated_at" END,'depth',CASE WHEN typeof(NEW."depth")='text' THEN NEW."depth"||'' ELSE NEW."depth" END,'seen_at',CASE WHEN typeof(NEW."seen_at")='text' THEN NEW."seen_at"||'' ELSE NEW."seen_at" END,'manual_unread',CASE WHEN typeof(NEW."manual_unread")='text' THEN NEW."manual_unread"||'' ELSE NEW."manual_unread" END,'archived_at',CASE WHEN typeof(NEW."archived_at")='text' THEN NEW."archived_at"||'' ELSE NEW."archived_at" END,'pinned_at',CASE WHEN typeof(NEW."pinned_at")='text' THEN NEW."pinned_at"||'' ELSE NEW."pinned_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."session_id"; END;
CREATE TRIGGER "session_capture_i_subagents" AFTER INSERT ON "subagents" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."parent_session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."parent_session_id",epoch,'subagents','upsert',json_object('row',json_object('agent_id',CASE WHEN typeof(NEW."agent_id")='text' THEN NEW."agent_id"||'' ELSE NEW."agent_id" END,'parent_session_id',CASE WHEN typeof(NEW."parent_session_id")='text' THEN NEW."parent_session_id"||'' ELSE NEW."parent_session_id" END,'session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'depth',CASE WHEN typeof(NEW."depth")='text' THEN NEW."depth"||'' ELSE NEW."depth" END,'title',CASE WHEN typeof(NEW."title")='text' THEN NEW."title"||'' ELSE NEW."title" END,'task',CASE WHEN typeof(NEW."task")='text' THEN NEW."task"||'' ELSE NEW."task" END,'status',CASE WHEN typeof(NEW."status")='text' THEN NEW."status"||'' ELSE NEW."status" END,'result',CASE WHEN typeof(NEW."result")='text' THEN NEW."result"||'' ELSE NEW."result" END,'error',CASE WHEN typeof(NEW."error")='text' THEN NEW."error"||'' ELSE NEW."error" END,'delivered',CASE WHEN typeof(NEW."delivered")='text' THEN NEW."delivered"||'' ELSE NEW."delivered" END,'model',CASE WHEN typeof(NEW."model")='text' THEN NEW."model"||'' ELSE NEW."model" END,'created_at',CASE WHEN typeof(NEW."created_at")='text' THEN NEW."created_at"||'' ELSE NEW."created_at" END,'finished_at',CASE WHEN typeof(NEW."finished_at")='text' THEN NEW."finished_at"||'' ELSE NEW."finished_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."parent_session_id"; END;
CREATE TRIGGER "session_capture_i_todos" AFTER INSERT ON "todos" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."session_id",epoch,'todos','upsert',json_object('row',json_object('session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'items',CASE WHEN typeof(NEW."items")='text' THEN NEW."items"||'' ELSE NEW."items" END,'updated_at',CASE WHEN typeof(NEW."updated_at")='text' THEN NEW."updated_at"||'' ELSE NEW."updated_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."session_id"; END;
CREATE TRIGGER "session_capture_i_uploads" AFTER INSERT ON "uploads" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."session_id",epoch,'uploads','upsert',json_object('row',json_object('file_id',CASE WHEN typeof(NEW."file_id")='text' THEN NEW."file_id"||'' ELSE NEW."file_id" END,'session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'name',CASE WHEN typeof(NEW."name")='text' THEN NEW."name"||'' ELSE NEW."name" END,'mime',CASE WHEN typeof(NEW."mime")='text' THEN NEW."mime"||'' ELSE NEW."mime" END,'size',CASE WHEN typeof(NEW."size")='text' THEN NEW."size"||'' ELSE NEW."size" END,'path',CASE WHEN typeof(NEW."path")='text' THEN NEW."path"||'' ELSE NEW."path" END,'created_at',CASE WHEN typeof(NEW."created_at")='text' THEN NEW."created_at"||'' ELSE NEW."created_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."session_id"; END;
CREATE TRIGGER "session_capture_i_usage" AFTER INSERT ON "usage" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."session_id",epoch,'usage','upsert',json_object('row',json_object('id',CASE WHEN typeof(NEW."id")='text' THEN NEW."id"||'' ELSE NEW."id" END,'session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'role',CASE WHEN typeof(NEW."role")='text' THEN NEW."role"||'' ELSE NEW."role" END,'model',CASE WHEN typeof(NEW."model")='text' THEN NEW."model"||'' ELSE NEW."model" END,'prompt_tokens',CASE WHEN typeof(NEW."prompt_tokens")='text' THEN NEW."prompt_tokens"||'' ELSE NEW."prompt_tokens" END,'completion_tokens',CASE WHEN typeof(NEW."completion_tokens")='text' THEN NEW."completion_tokens"||'' ELSE NEW."completion_tokens" END,'ts',CASE WHEN typeof(NEW."ts")='text' THEN NEW."ts"||'' ELSE NEW."ts" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."session_id"; END;
CREATE TRIGGER "session_capture_u_approvals" AFTER UPDATE ON "approvals" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."session_id",epoch,'approvals','upsert',json_object('row',json_object('approval_id',CASE WHEN typeof(NEW."approval_id")='text' THEN NEW."approval_id"||'' ELSE NEW."approval_id" END,'tool',CASE WHEN typeof(NEW."tool")='text' THEN NEW."tool"||'' ELSE NEW."tool" END,'payload',CASE WHEN typeof(NEW."payload")='text' THEN NEW."payload"||'' ELSE NEW."payload" END,'scope',CASE WHEN typeof(NEW."scope")='text' THEN NEW."scope"||'' ELSE NEW."scope" END,'origin',CASE WHEN typeof(NEW."origin")='text' THEN NEW."origin"||'' ELSE NEW."origin" END,'session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'status',CASE WHEN typeof(NEW."status")='text' THEN NEW."status"||'' ELSE NEW."status" END,'decision',CASE WHEN typeof(NEW."decision")='text' THEN NEW."decision"||'' ELSE NEW."decision" END,'edited_payload',CASE WHEN typeof(NEW."edited_payload")='text' THEN NEW."edited_payload"||'' ELSE NEW."edited_payload" END,'reason',CASE WHEN typeof(NEW."reason")='text' THEN NEW."reason"||'' ELSE NEW."reason" END,'created_at',CASE WHEN typeof(NEW."created_at")='text' THEN NEW."created_at"||'' ELSE NEW."created_at" END,'decided_at',CASE WHEN typeof(NEW."decided_at")='text' THEN NEW."decided_at"||'' ELSE NEW."decided_at" END,'card',CASE WHEN typeof(NEW."card")='text' THEN NEW."card"||'' ELSE NEW."card" END,'message_id',CASE WHEN typeof(NEW."message_id")='text' THEN NEW."message_id"||'' ELSE NEW."message_id" END,'job_id',CASE WHEN typeof(NEW."job_id")='text' THEN NEW."job_id"||'' ELSE NEW."job_id" END,'idea_id',CASE WHEN typeof(NEW."idea_id")='text' THEN NEW."idea_id"||'' ELSE NEW."idea_id" END,'turn_id',CASE WHEN typeof(NEW."turn_id")='text' THEN NEW."turn_id"||'' ELSE NEW."turn_id" END,'audit',CASE WHEN typeof(NEW."audit")='text' THEN NEW."audit"||'' ELSE NEW."audit" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."session_id"; END;
CREATE TRIGGER "session_capture_u_compactions" AFTER UPDATE ON "compactions" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."session_id",epoch,'compactions','upsert',json_object('row',json_object('compaction_id',CASE WHEN typeof(NEW."compaction_id")='text' THEN NEW."compaction_id"||'' ELSE NEW."compaction_id" END,'session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'first_message_id',CASE WHEN typeof(NEW."first_message_id")='text' THEN NEW."first_message_id"||'' ELSE NEW."first_message_id" END,'last_message_id',CASE WHEN typeof(NEW."last_message_id")='text' THEN NEW."last_message_id"||'' ELSE NEW."last_message_id" END,'replaced',CASE WHEN typeof(NEW."replaced")='text' THEN NEW."replaced"||'' ELSE NEW."replaced" END,'summary_message_id',CASE WHEN typeof(NEW."summary_message_id")='text' THEN NEW."summary_message_id"||'' ELSE NEW."summary_message_id" END,'summary_text',CASE WHEN typeof(NEW."summary_text")='text' THEN NEW."summary_text"||'' ELSE NEW."summary_text" END,'flushed',CASE WHEN typeof(NEW."flushed")='text' THEN NEW."flushed"||'' ELSE NEW."flushed" END,'model',CASE WHEN typeof(NEW."model")='text' THEN NEW."model"||'' ELSE NEW."model" END,'created_at',CASE WHEN typeof(NEW."created_at")='text' THEN NEW."created_at"||'' ELSE NEW."created_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."session_id"; END;
CREATE TRIGGER "session_capture_u_message_reactions" AFTER UPDATE ON "message_reactions" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."session_id",epoch,'message_reactions','upsert',json_object('row',json_object('message_id',CASE WHEN typeof(NEW."message_id")='text' THEN NEW."message_id"||'' ELSE NEW."message_id" END,'by',CASE WHEN typeof(NEW."by")='text' THEN NEW."by"||'' ELSE NEW."by" END,'emoji',CASE WHEN typeof(NEW."emoji")='text' THEN NEW."emoji"||'' ELSE NEW."emoji" END,'emoji_key',CASE WHEN typeof(NEW."emoji_key")='text' THEN NEW."emoji_key"||'' ELSE NEW."emoji_key" END,'noted_key',CASE WHEN typeof(NEW."noted_key")='text' THEN NEW."noted_key"||'' ELSE NEW."noted_key" END,'noted_emoji',CASE WHEN typeof(NEW."noted_emoji")='text' THEN NEW."noted_emoji"||'' ELSE NEW."noted_emoji" END,'session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'updated_at',CASE WHEN typeof(NEW."updated_at")='text' THEN NEW."updated_at"||'' ELSE NEW."updated_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."session_id"; END;
CREATE TRIGGER "session_capture_u_messages" AFTER UPDATE ON "messages" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."session_id",epoch,'messages','upsert',json_object('row',json_object('message_id',CASE WHEN typeof(NEW."message_id")='text' THEN NEW."message_id"||'' ELSE NEW."message_id" END,'session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'role',CASE WHEN typeof(NEW."role")='text' THEN NEW."role"||'' ELSE NEW."role" END,'content',CASE WHEN typeof(NEW."content")='text' THEN NEW."content"||'' ELSE NEW."content" END,'tool_calls',CASE WHEN typeof(NEW."tool_calls")='text' THEN NEW."tool_calls"||'' ELSE NEW."tool_calls" END,'tool_call_id',CASE WHEN typeof(NEW."tool_call_id")='text' THEN NEW."tool_call_id"||'' ELSE NEW."tool_call_id" END,'name',CASE WHEN typeof(NEW."name")='text' THEN NEW."name"||'' ELSE NEW."name" END,'reply_to',CASE WHEN typeof(NEW."reply_to")='text' THEN NEW."reply_to"||'' ELSE NEW."reply_to" END,'meta',CASE WHEN typeof(NEW."meta")='text' THEN NEW."meta"||'' ELSE NEW."meta" END,'compacted',CASE WHEN typeof(NEW."compacted")='text' THEN NEW."compacted"||'' ELSE NEW."compacted" END,'created_at',CASE WHEN typeof(NEW."created_at")='text' THEN NEW."created_at"||'' ELSE NEW."created_at" END,'reply_target',CASE WHEN typeof(NEW."reply_target")='text' THEN NEW."reply_target"||'' ELSE NEW."reply_target" END,'updated_at',CASE WHEN typeof(NEW."updated_at")='text' THEN NEW."updated_at"||'' ELSE NEW."updated_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."session_id"; END;
CREATE TRIGGER "session_capture_u_presentations" AFTER UPDATE ON "presentations" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."session_id",epoch,'presentations','upsert',json_object('row',json_object('presentation_id',CASE WHEN typeof(NEW."presentation_id")='text' THEN NEW."presentation_id"||'' ELSE NEW."presentation_id" END,'kind',CASE WHEN typeof(NEW."kind")='text' THEN NEW."kind"||'' ELSE NEW."kind" END,'data',CASE WHEN typeof(NEW."data")='text' THEN NEW."data"||'' ELSE NEW."data" END,'session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'message_id',CASE WHEN typeof(NEW."message_id")='text' THEN NEW."message_id"||'' ELSE NEW."message_id" END,'state',CASE WHEN typeof(NEW."state")='text' THEN NEW."state"||'' ELSE NEW."state" END,'created_at',CASE WHEN typeof(NEW."created_at")='text' THEN NEW."created_at"||'' ELSE NEW."created_at" END,'updated_at',CASE WHEN typeof(NEW."updated_at")='text' THEN NEW."updated_at"||'' ELSE NEW."updated_at" END,'state_seq',CASE WHEN typeof(NEW."state_seq")='text' THEN NEW."state_seq"||'' ELSE NEW."state_seq" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."session_id"; END;
CREATE TRIGGER "session_capture_u_sessions" AFTER UPDATE ON "sessions" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."session_id",epoch,'sessions','upsert',json_object('row',json_object('session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'kind',CASE WHEN typeof(NEW."kind")='text' THEN NEW."kind"||'' ELSE NEW."kind" END,'title',CASE WHEN typeof(NEW."title")='text' THEN NEW."title"||'' ELSE NEW."title" END,'parent_id',CASE WHEN typeof(NEW."parent_id")='text' THEN NEW."parent_id"||'' ELSE NEW."parent_id" END,'context',CASE WHEN typeof(NEW."context")='text' THEN NEW."context"||'' ELSE NEW."context" END,'summary',CASE WHEN typeof(NEW."summary")='text' THEN NEW."summary"||'' ELSE NEW."summary" END,'pinned',CASE WHEN typeof(NEW."pinned")='text' THEN NEW."pinned"||'' ELSE NEW."pinned" END,'archived',CASE WHEN typeof(NEW."archived")='text' THEN NEW."archived"||'' ELSE NEW."archived" END,'created_at',CASE WHEN typeof(NEW."created_at")='text' THEN NEW."created_at"||'' ELSE NEW."created_at" END,'updated_at',CASE WHEN typeof(NEW."updated_at")='text' THEN NEW."updated_at"||'' ELSE NEW."updated_at" END,'depth',CASE WHEN typeof(NEW."depth")='text' THEN NEW."depth"||'' ELSE NEW."depth" END,'seen_at',CASE WHEN typeof(NEW."seen_at")='text' THEN NEW."seen_at"||'' ELSE NEW."seen_at" END,'manual_unread',CASE WHEN typeof(NEW."manual_unread")='text' THEN NEW."manual_unread"||'' ELSE NEW."manual_unread" END,'archived_at',CASE WHEN typeof(NEW."archived_at")='text' THEN NEW."archived_at"||'' ELSE NEW."archived_at" END,'pinned_at',CASE WHEN typeof(NEW."pinned_at")='text' THEN NEW."pinned_at"||'' ELSE NEW."pinned_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."session_id"; END;
CREATE TRIGGER "session_capture_u_subagents" AFTER UPDATE ON "subagents" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."parent_session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."parent_session_id",epoch,'subagents','upsert',json_object('row',json_object('agent_id',CASE WHEN typeof(NEW."agent_id")='text' THEN NEW."agent_id"||'' ELSE NEW."agent_id" END,'parent_session_id',CASE WHEN typeof(NEW."parent_session_id")='text' THEN NEW."parent_session_id"||'' ELSE NEW."parent_session_id" END,'session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'depth',CASE WHEN typeof(NEW."depth")='text' THEN NEW."depth"||'' ELSE NEW."depth" END,'title',CASE WHEN typeof(NEW."title")='text' THEN NEW."title"||'' ELSE NEW."title" END,'task',CASE WHEN typeof(NEW."task")='text' THEN NEW."task"||'' ELSE NEW."task" END,'status',CASE WHEN typeof(NEW."status")='text' THEN NEW."status"||'' ELSE NEW."status" END,'result',CASE WHEN typeof(NEW."result")='text' THEN NEW."result"||'' ELSE NEW."result" END,'error',CASE WHEN typeof(NEW."error")='text' THEN NEW."error"||'' ELSE NEW."error" END,'delivered',CASE WHEN typeof(NEW."delivered")='text' THEN NEW."delivered"||'' ELSE NEW."delivered" END,'model',CASE WHEN typeof(NEW."model")='text' THEN NEW."model"||'' ELSE NEW."model" END,'created_at',CASE WHEN typeof(NEW."created_at")='text' THEN NEW."created_at"||'' ELSE NEW."created_at" END,'finished_at',CASE WHEN typeof(NEW."finished_at")='text' THEN NEW."finished_at"||'' ELSE NEW."finished_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."parent_session_id"; END;
CREATE TRIGGER "session_capture_u_todos" AFTER UPDATE ON "todos" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."session_id",epoch,'todos','upsert',json_object('row',json_object('session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'items',CASE WHEN typeof(NEW."items")='text' THEN NEW."items"||'' ELSE NEW."items" END,'updated_at',CASE WHEN typeof(NEW."updated_at")='text' THEN NEW."updated_at"||'' ELSE NEW."updated_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."session_id"; END;
CREATE TRIGGER "session_capture_u_uploads" AFTER UPDATE ON "uploads" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."session_id",epoch,'uploads','upsert',json_object('row',json_object('file_id',CASE WHEN typeof(NEW."file_id")='text' THEN NEW."file_id"||'' ELSE NEW."file_id" END,'session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'name',CASE WHEN typeof(NEW."name")='text' THEN NEW."name"||'' ELSE NEW."name" END,'mime',CASE WHEN typeof(NEW."mime")='text' THEN NEW."mime"||'' ELSE NEW."mime" END,'size',CASE WHEN typeof(NEW."size")='text' THEN NEW."size"||'' ELSE NEW."size" END,'path',CASE WHEN typeof(NEW."path")='text' THEN NEW."path"||'' ELSE NEW."path" END,'created_at',CASE WHEN typeof(NEW."created_at")='text' THEN NEW."created_at"||'' ELSE NEW."created_at" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."session_id"; END;
CREATE TRIGGER "session_capture_u_usage" AFTER UPDATE ON "usage" WHEN (SELECT applying FROM session_log_control WHERE id=1)=0 AND EXISTS (SELECT 1 FROM session_local_owner WHERE session_id=NEW."session_id") BEGIN INSERT INTO session_log(session_id,epoch,tbl,op,row_json,ts) SELECT NEW."session_id",epoch,'usage','upsert',json_object('row',json_object('id',CASE WHEN typeof(NEW."id")='text' THEN NEW."id"||'' ELSE NEW."id" END,'session_id',CASE WHEN typeof(NEW."session_id")='text' THEN NEW."session_id"||'' ELSE NEW."session_id" END,'role',CASE WHEN typeof(NEW."role")='text' THEN NEW."role"||'' ELSE NEW."role" END,'model',CASE WHEN typeof(NEW."model")='text' THEN NEW."model"||'' ELSE NEW."model" END,'prompt_tokens',CASE WHEN typeof(NEW."prompt_tokens")='text' THEN NEW."prompt_tokens"||'' ELSE NEW."prompt_tokens" END,'completion_tokens',CASE WHEN typeof(NEW."completion_tokens")='text' THEN NEW."completion_tokens"||'' ELSE NEW."completion_tokens" END,'ts',CASE WHEN typeof(NEW."ts")='text' THEN NEW."ts"||'' ELSE NEW."ts" END)),((julianday('now')-2440587.5)*86400.0) FROM session_local_owner WHERE session_id=NEW."session_id"; END;
CREATE TRIGGER units_fts_ad AFTER DELETE ON units BEGIN
  INSERT INTO units_fts(units_fts, rowid, title, body_md) VALUES ('delete', old.rowid, old.title, old.body_md); END;
CREATE TRIGGER units_fts_ai AFTER INSERT ON units BEGIN
  INSERT INTO units_fts(rowid, title, body_md) VALUES (new.rowid, new.title, new.body_md); END;
CREATE TRIGGER units_fts_au AFTER UPDATE OF title, body_md ON units BEGIN
  INSERT INTO units_fts(units_fts, rowid, title, body_md) VALUES ('delete', old.rowid, old.title, old.body_md);
  INSERT INTO units_fts(rowid, title, body_md) VALUES (new.rowid, new.title, new.body_md); END;
-- 块1（B1）：回合账本。线上结构里没有这张表，新代码开库时由 store/db.py 的 SCHEMA 建（CREATE TABLE IF NOT EXISTS，幂等）；
-- 夹具补一份列集合完全一致的 DDL，test_live_schema_open 才能逐表比对列。
CREATE TABLE turns (
  turn_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, run_id TEXT NOT NULL, input_message_id TEXT,
  origin TEXT NOT NULL DEFAULT 'chat', status TEXT NOT NULL DEFAULT 'claimed', stop_how TEXT,
  created_at REAL NOT NULL, settled_at REAL);

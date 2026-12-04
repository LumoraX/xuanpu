# 迁移集合 `memory_vector`

- 归属：N5（关系版图，语义索引）
- 方言：postgres、sqlite
- 只在第二版的 `relation_map` 段生效时声明（`server/composition/relation_map.py`）；Postgres 上开了开关要跑一次 `xuanpu migrate`。

表 `xp_vectors(owner_id, namespace, id, model, dims, vector, label, updated_at)`：向量存 float32 小端字节串，精确余弦在进程里用 `numpy` 算（不用 `sqlite-vec`、`pgvector`，理由见 W3-0 契约稿第 8.3 节）。Postgres 上按 `owner_id` 开行级安全并 `FORCE`，与核心集合 0001 同一写法。

脚本命名 `NNNN_<名字>.<方言>.sql`，号码从 0001 连续；只往本集合加脚本，不改已发布的脚本。

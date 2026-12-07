# Redis 实时聊天室

《酒店卡口基于 NoSQL 数据库检索技术项目实践》· 项目一
**用 Redis 开发一个聊天室网站** —— MySQL 8.0 存持久事实，Redis 5.0 扛实时状态。

分层单体（Layered Monolith）+ 旁路缓存（Cache-Aside）+ 热冷分层存储（Hot-Cold Tiering）。

---

## 1. 这套东西解决什么问题

50 人以内的内部聊天室，看起来很简单：输入昵称进来，看到最近消息，发消息。

难的是**同一条功能路径上压着两种相反的需求**：

| 需求 | 要什么 | 谁来扛 |
|---|---|---|
| 实时 | 毫秒级写入、在线人数、刷屏判定 | Redis（内存） |
| 持久 | 历史一条都不能丢、重启后还在 | MySQL（磁盘） |

只用 Redis：历史全在内存里，50 人聊一个月就能吃掉几百 MB，而且 `SAVE` 一次就卡一下；
只用 MySQL：每次刷屏判定、每次在线心跳都打一次 SQL，50 人就能把连接池打满。

所以拆成：**Redis 当可重建的加速层，MySQL 当不可替代的持久层**。

## 2. 目录结构

```
redis-chatroom/
├─ app.py                     入口：启动前自检 Redis / MySQL，连不上直接报原因
├─ config.py                  全部参数走环境变量，默认值对齐指导书
├─ requirements.txt
├─ run.bat                    一键启动（先拉起 redis-server，再起 Flask）
├─ chatroom/
│  ├─ webapp.py               应用工厂、蓝本注册、503/404/500 处理
│  ├─ core.py                 服务容器（懒加载单例）
│  ├─ views/                  ← 视图层：只渲染、只读 Cookie、只校验表单
│  │  ├─ auth.py              登录 / 登出 / 会话校验
│  │  └─ room.py              聊天室页 + 5 组 API
│  ├─ services/               ← 服务层：唯一能碰存储的地方
│  │  ├─ realtime.py          Redis：占位、令牌、热窗口、在线、限流、计数
│  │  ├─ persist.py           MySQL：账号、归档、历史、审计
│  │  └─ archiver.py          归档线程（0.5s/轮）+ 在线清理线程（60s/轮）
│  ├─ storage/                ← 存储层：连接与 key 登记
│  │  ├─ redis_client.py
│  │  ├─ mysql.py             连接池 + 健康检查 + 降级标记
│  │  └─ keys.py              Redis key 登记表（代码版）
│  ├─ templates/              base / login / room / error
│  └─ static/                 css + chat.js
├─ sql/01_schema.sql          建库建表（可重复执行，含自检查询）
├─ scripts/
│  ├─ verify_all.py           F1~F7 一键功能验收
│  ├─ test_concurrency.py     N1：10 线程 × 10 轮
│  ├─ test_latency.py         N2/N3：P95 与落地时延
│  ├─ reconcile.py            两库对账
│  ├─ rebuild_redis.py        N4：清空 Redis 后重建
│  ├─ check_layering.py       A1：视图层静态检查
│  └─ seed_demo.py            造演示数据
├─ docs/                      架构 / 数据架构 / 测试记录
└─ test_output/               脚本跑完的 JSON 结果（自动生成）
```

## 3. 跑起来

**前置**：MySQL 8.0 已启动；Redis 5.0 已启动。

```bash
# 1) 建库建表（只需要一次）
mysql -uroot -p --default-character-set=utf8mb4 < sql/01_schema.sql

# 2) 建应用账号（root 执行一次）
mysql -uroot -p -e "CREATE USER IF NOT EXISTS 'chat_app'@'localhost' IDENTIFIED BY 'chat_app_pwd';
GRANT ALL PRIVILEGES ON chatroom.* TO 'chat_app'@'localhost'; FLUSH PRIVILEGES;"

# 3) 装依赖
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt

# 4) 启动
.venv\Scripts\python app.py
```

浏览器打开 <http://127.0.0.1:5000>，输昵称就能聊。Windows 上直接双击 `run.bat` 也行。

连接参数全部可用环境变量覆盖（换机器不用改代码）：

```
CHAT_MYSQL_HOST / CHAT_MYSQL_PORT / CHAT_MYSQL_USER / CHAT_MYSQL_PASSWORD / CHAT_MYSQL_DB
CHAT_REDIS_HOST / CHAT_REDIS_PORT / CHAT_REDIS_DB / CHAT_REDIS_PASSWORD
CHAT_PORT
```

## 4. 验收怎么跑

服务起来后，另开一个终端：

```bash
.venv\Scripts\python scripts\verify_all.py     # F1~F7 功能验收（约 40 秒）
.venv\Scripts\python scripts\test_concurrency.py  # N1 并发（10 线程 × 10 轮）
.venv\Scripts\python scripts\test_latency.py 1000 # N2/N3 压测 + 落地时延
.venv\Scripts\python scripts\reconcile.py      # 两库对账，差异必须为 0
.venv\Scripts\python scripts\rebuild_redis.py --flush  # N4 清空 Redis 再重建
.venv\Scripts\python scripts\check_layering.py # A1 分层静态检查
```

各脚本会把结果写进 `test_output/*.json`，`docs/测试记录.md` 里是这次的实测数据。

## 5. 三个值得讲的设计点

**① 一切「判断 + 写入」都是单条命令**

| 动作 | 用的命令 | 为什么不能用「先读后写」 |
|---|---|---|
| 昵称占位 | `SADD chat:nicknames nick` | `SISMEMBER` + `SADD` 两步之间，另一个线程也能通过 |
| 单点登录 | `SET chat:nick_token:{nick} token NX EX 1800` | 先 `GET` 再 `SET`，两个请求都会以为自己抢到了 |
| 刷屏判定 | `SET chat:dup:{nick}:{hash} 1 NX EX 120` | 同上，并发下会放过去两条重复内容 |

**② 归档用 RPOPLPUSH 做可靠队列**

发送只写 Redis，`LPUSH chat:archive:pending`；归档线程 `RPOPLPUSH` 到 `processing`，
落库成功才 `LREM`。进程中途被杀，消息还躺在 `processing` 里，下次启动自动回灌。
配合 `message.msg_id` 唯一索引，重复写会被丢弃 —— 这就是幂等。

**③ 热窗口只回填 200 条**

缓存未命中时，从 MySQL 取最近 200 条回填，**不做全量回灌**。
否则一次冷启动就会把整段历史塞进内存，热冷分层直接失效。

## 6. 常见问题

**Q：Redis 没启动会怎样？**
页面 503，提示先运行 `D:\NoSQL\redis\redis-server.exe`。实时层没了，聊天室没有可降级的形态。

**Q：MySQL 没启动会怎样？**
能登录、能收发、能看热窗口；历史翻页返回 503，页面顶部出现橙色降级横幅。
期间新建的昵称会进 `chat:account:pending`，MySQL 恢复后由归档线程补写，两库不会留缺口。

**Q：关了浏览器再打开，提示昵称被占用？**
令牌还在 30 分钟有效期内。直接点「顶号登录」，或者等 10 分钟（无活动视为离线）再进。

**Q：`DROP DATABASE` 卡住不动？**
连接池如果是 `autocommit=False`，一条只读 `SELECT` 也会留下未结束的事务、持有元数据锁。
本项目连接池默认 `autocommit=True`，需要原子性的批量写才显式 `begin/commit`。

**Q：Redis 从别的地方启动后，数据像是全丢了？**
`redis.windows.conf` 里 `dir` 原来是 `./`，快照文件 `dump.rdb` 会落在**启动时所在的目录**。
换个目录启动 redis-server，它在那里找不到 `dump.rdb`，就以空数据启动 —— 看起来就像数据丢了。
本项目已把它改成绝对路径 `dir D:/NoSQL/redis`，从哪个目录启动都读同一份快照。
如果你重新装了 Redis，记得先检查这一行。

**Q：`/status` 和 `/api/status` 有什么区别？**
`/status` 是给人看的页面（三张卡片，每 2 秒自动刷新）；`/api/status` 是原始 JSON，给脚本和 curl 用。
聊天室侧栏那个「运行状态」链接现在指向 `/status`，直接点开不会再看到一堆裸 JSON。

# -*- coding: utf-8 -*-
"""Redis key 登记表（唯一一处定义，服务层与脚本都从这里取）。

指导书 5.2 要求：命名可自定，但必须统一前缀并在文档中登记。
这里就是那份登记表的「代码版本」——docs/数据架构说明.md 里的表格与本文件逐条一致。
"""

PREFIX = "chat:"

# 1) 昵称占用集合  SET  昵称原子去重  不过期  能从 account 表全量重建
KEY_NICKNAMES = PREFIX + "nicknames"

# 2) 会话令牌  STRING(JSON)  登录态校验  必须有过期时间(30min 滑动)  不能重建，需重新登录
KEY_SESSION = PREFIX + "sess:"            # + token

# 2b) 昵称 -> 当前 token 指针  STRING  单点登录判定（SET NX 原子占位）  与令牌同寿命
KEY_NICK_TOKEN = PREFIX + "nick_token:"   # + nickname

# 3) 热消息窗口  LIST(JSON)  最近 200 条顺序读写  靠 LTRIM 控长，不设过期  能从 message 表最近 200 条重建
KEY_HOT = PREFIX + "hot"

# 4) 在线集合  SET  在线人数与成员判断  靠定时清理  不能重建，属易失状态
KEY_ONLINE = PREFIX + "online"

# 5) 活跃时间映射  HASH  昵称 -> 最近活跃时间戳  靠定时清理  不能重建，属易失状态
KEY_ACTIVE = PREFIX + "active"

# 6) 刷屏限制标记  STRING  重复内容判定  120 秒自动过期  不需要重建
KEY_DUP = PREFIX + "dup:"                 # + nickname:content_hash

# 7) 每昵称消息序号计数器  HASH  昵称 -> seq  不过期  能从 message 表 MAX(seq) 重建
KEY_SEQ = PREFIX + "seq"

# 8) 归档待写队列  LIST(JSON)  写后异步落库的可靠队列  不过期  丢了会少消息，靠重建脚本兜底
KEY_ARCHIVE_PENDING = PREFIX + "archive:pending"

# 9) 归档处理中队列  LIST(JSON)  已出队未落库，重启时回灌 pending，防止进程被杀丢消息
KEY_ARCHIVE_PROCESSING = PREFIX + "archive:processing"

# 10) 账号待写集合  SET  降级期间新建的昵称先记这里，MySQL 恢复后由归档线程补写
#     （否则 Redis 里有昵称、MySQL 里没有账号，「唯一性的最终裁决」就出现缺口）
KEY_ACCOUNT_PENDING = PREFIX + "account:pending"


def session_key(token: str) -> str:
    return KEY_SESSION + token


def nick_token_key(nickname: str) -> str:
    return KEY_NICK_TOKEN + nickname


def dup_key(nickname: str, content_hash: str) -> str:
    return f"{KEY_DUP}{nickname}:{content_hash}"

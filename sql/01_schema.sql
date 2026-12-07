/* ============================================================================
   《酒店卡口基于 NoSQL 数据库检索技术项目实践》 · 项目一
   用 Redis 开发一个聊天室网站 —— 冷区（MySQL 8.0）建库建表脚本
   ----------------------------------------------------------------------------
   执行：mysql -uroot -p --default-character-set=utf8mb4 < sql/01_schema.sql
        或在 Navicat / Workbench 里直接运行本文件（编码选 UTF-8）
   特性：可重复执行（先删后建），不依赖任何手工界面操作
   规模：1 个库 + 3 张表 + 6 个索引（含 3 个唯一约束）
   ============================================================================ */

DROP DATABASE IF EXISTS `chatroom`;
CREATE DATABASE `chatroom`
    DEFAULT CHARACTER SET utf8mb4
    COLLATE utf8mb4_general_ci;
USE `chatroom`;

SET NAMES utf8mb4;

/* ----------------------------------------------------------------------------
   表 1：account 账号表
   语义：昵称即账号。昵称唯一性的「最终裁决」在这里 —— Redis 的昵称占用集合
         只是内存里的快速闸门，被清空后可以从本表全量重建。
   ---------------------------------------------------------------------------- */
CREATE TABLE `account` (
    `id`            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '账号ID',
    `nickname`      VARCHAR(32)     NOT NULL                COMMENT '昵称，1~32 字符，全局唯一',
    `status`        TINYINT         NOT NULL DEFAULT 1      COMMENT '状态：1 正常，0 禁用',
    `created_at`    DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    `last_login_at` DATETIME        DEFAULT NULL            COMMENT '最近登录时间',
    PRIMARY KEY (`id`),
    UNIQUE KEY `uk_nickname` (`nickname`)                    COMMENT '昵称唯一约束：并发登录的最后一道闸门',
    KEY `idx_created_at` (`created_at`)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT = '账号表（昵称唯一性的最终裁决）';

/* ----------------------------------------------------------------------------
   表 2：message 消息表
   语义：消息的「持久事实」。
     · msg_id      —— 幂等键，与 Redis 消息体里是同一个值，重复归档必被丢弃
     · seq         —— 该昵称内的第几条，配合 nickname 建复合唯一索引，
                      既能在重建时校验连续性，也能防止同一条消息写两遍
     · id          —— 全局自增主键，历史分页走 id 游标（比 OFFSET 稳定）
   ---------------------------------------------------------------------------- */
CREATE TABLE `message` (
    `id`        BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '全局自增ID，历史翻页游标',
    `msg_id`    CHAR(36)        NOT NULL                COMMENT '幂等键（UUID），Redis 与 MySQL 共用同一值',
    `nickname`  VARCHAR(32)     NOT NULL                COMMENT '发送者昵称（冗余存储，读历史不关联账号表）',
    `seq`       BIGINT UNSIGNED NOT NULL                COMMENT '该昵称内的消息序号，从 1 开始',
    `content`   VARCHAR(500)    NOT NULL                COMMENT '消息内容，单条不超过 500 字',
    `sent_at`   DATETIME(3)     NOT NULL                COMMENT '发送时间（毫秒精度）',
    PRIMARY KEY (`id`),
    UNIQUE KEY `uk_msg_id` (`msg_id`)                    COMMENT '幂等键唯一约束：重复归档被丢弃',
    UNIQUE KEY `uk_nickname_seq` (`nickname`, `seq`)     COMMENT '昵称+序号复合唯一索引',
    KEY `idx_sent_at` (`sent_at`)                        COMMENT '时间索引：按时间范围归档/对账',
    KEY `idx_nickname_sent` (`nickname`, `sent_at`)      COMMENT '昵称+时间复合索引：查某人的发言'
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT = '消息表（历史消息的唯一来源）';

/* ----------------------------------------------------------------------------
   表 3：audit_log 审计表
   语义：登录 / 登出留痕。持久服务层的职责，不参与任何毫秒级判定。
   ---------------------------------------------------------------------------- */
CREATE TABLE `audit_log` (
    `id`         BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '审计ID',
    `nickname`   VARCHAR(32)     NOT NULL                COMMENT '昵称',
    `action`     ENUM('login','logout') NOT NULL         COMMENT '动作：登录或登出',
    `ip`         VARCHAR(45)     NOT NULL                COMMENT '来源IP（兼容 IPv6）',
    `created_at` DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '发生时间',
    PRIMARY KEY (`id`),
    KEY `idx_nickname_time` (`nickname`, `created_at`)   COMMENT '昵称+时间复合索引',
    KEY `idx_action_time` (`action`, `created_at`)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT = '审计表（登录/登出留痕）';

/* ----------------------------------------------------------------------------
   自检：确认三张表与约束都已建立
   ---------------------------------------------------------------------------- */
SELECT
    TABLE_NAME                                              AS 表名,
    (SELECT COUNT(*) FROM information_schema.COLUMNS c
      WHERE c.TABLE_SCHEMA = 'chatroom' AND c.TABLE_NAME = t.TABLE_NAME) AS 字段数,
    (SELECT COUNT(*) FROM information_schema.STATISTICS s
      WHERE s.TABLE_SCHEMA = 'chatroom' AND s.TABLE_NAME = t.TABLE_NAME
        AND s.NON_UNIQUE = 0 AND s.INDEX_NAME <> 'PRIMARY') AS 唯一约束数,
    (SELECT COUNT(*) FROM information_schema.STATISTICS s2
      WHERE s2.TABLE_SCHEMA = 'chatroom' AND s2.TABLE_NAME = t.TABLE_NAME
        AND s2.NON_UNIQUE = 1)                              AS 普通索引列数
FROM information_schema.TABLES t
WHERE t.TABLE_SCHEMA = 'chatroom'
ORDER BY t.TABLE_NAME;

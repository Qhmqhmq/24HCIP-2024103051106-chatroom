-- ============================================================
-- 项目一：用 Redis 开发一个聊天室网站
-- MySQL 冷区（权威持久层）建库建表脚本
-- 执行方式：mysql -uroot -p < sql/01_schema.sql
-- ============================================================

CREATE DATABASE IF NOT EXISTS chatroom
  DEFAULT CHARACTER SET utf8mb4
  COLLATE utf8mb4_0900_ai_ci;

USE chatroom;

-- ------------------------------------------------------------
-- 账号表：昵称唯一性的最终裁决方（Redis 里的集合只是加速层）
-- ------------------------------------------------------------
DROP TABLE IF EXISTS account;
CREATE TABLE account (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  nickname      VARCHAR(32)     NOT NULL                COMMENT '昵称 1-32 字符',
  status        TINYINT         NOT NULL DEFAULT 1       COMMENT '1 正常 / 0 禁用',
  created_at    DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_login_at DATETIME        NULL                     COMMENT '最近登录时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_nickname (nickname)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='账号表';

-- ------------------------------------------------------------
-- 消息表：历史消息的权威来源，支持翻页
-- 幂等键与 Redis 消息体里的是同一个值，重复归档会被唯一索引丢弃
-- ------------------------------------------------------------
DROP TABLE IF EXISTS message;
CREATE TABLE message (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  idem_key    CHAR(36)        NOT NULL COMMENT '幂等键(UUID)，唯一索引防重复归档',
  nickname    VARCHAR(32)     NOT NULL COMMENT '冗余存昵称，读历史不做关联',
  seq         BIGINT UNSIGNED NOT NULL COMMENT '全局递增序号，游标分页依据',
  content     VARCHAR(500)    NOT NULL COMMENT '消息内容，单条不超过 500 字',
  sent_at     DATETIME(3)     NOT NULL COMMENT '客户端发送时间(毫秒)',
  created_at  DATETIME(3)     NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '归档落库时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_idem_key (idem_key),
  KEY idx_sent_at (sent_at),
  KEY idx_nickname_seq (nickname, seq),
  KEY idx_seq (seq)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='消息表';

-- ------------------------------------------------------------
-- 审计表：登录登出留痕
-- ------------------------------------------------------------
DROP TABLE IF EXISTS audit_log;
CREATE TABLE audit_log (
  id         BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  nickname   VARCHAR(32)     NOT NULL,
  action     ENUM('login','logout') NOT NULL,
  ip         VARCHAR(45)     NOT NULL COMMENT '来源 IP，兼容 IPv6',
  created_at DATETIME(3)     NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (id),
  KEY idx_nickname_time (nickname, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='审计表';

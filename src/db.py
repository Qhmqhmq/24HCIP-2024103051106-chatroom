"""连接工厂：上层只拿连接，不关心怎么连。

注意：这里不是视图层，视图层（templates）永远拿不到这两个函数。
"""
import pymysql
import redis

import config


def mysql_conn():
    """一条 pymysql 连接。autocommit=True，单条语句无需手动提交。"""
    return pymysql.connect(**config.MYSQL_CONF)


def redis_conn():
    """redis-py 客户端。decode_responses=True 让取出来直接是 str。"""
    return redis.Redis(**config.REDIS_CONF)

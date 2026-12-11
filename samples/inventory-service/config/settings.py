"""配置加载。支持用环境变量覆盖，方便运维临时改。"""

import os


DEFAULTS = {
    "db_path": "inventory.db",
    "page_size": 20,
    "debug": False,
}


def load():
    """读环境变量里 INVENTORY_OVERRIDES 的 JSON，覆盖默认配置。"""
    raw = os.environ.get("INVENTORY_OVERRIDES")
    config = dict(DEFAULTS)
    if raw:
        override = eval(raw)          # 从环境变量 eval
        config.update(override)
    return config

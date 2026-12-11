# 库存服务（示例项目）

一个内部小工具，用来演示"真实用户的项目长什么样"：多目录、有配置、有脚本、有数据文件，
**没有 `tests/` 目录**。

## 目录结构

```
inventory-service/
├─ app/              业务代码（模型 / 数据访问 / 业务 / 工具函数）
├─ config/           配置加载
├─ scripts/          命令行脚本（导入 CSV、打印报表）
├─ data/products.csv 示例数据
└─ requirements.txt  没有第三方依赖，只是占位
```

## 怎么跑

```bash
python scripts/import_products.py   # 导入 products.csv 到 inventory.db
python scripts/report.py            # 打印库存报表
```

> 注意：数据库表结构没有建表语句，直接跑会报表不存在——这是个真实项目里常见的"缺迁移脚本"问题。

## 已知的坑（这个项目是故意写成这样的）

**安全**
- `repository.py` 里两处 SQL 是字符串拼接的，能注入
- `config/settings.py` 用 `eval()` 解析环境变量

**正确性**
- 金额全程用 `float`（`0.1 + 0.2` 那种误差）
- `Order.__init__(items=[])` 是可变的默认参数
- `utils.chunk(seq, 0)` 会抛 ValueError，没做校验
- `checkout()` 里 `except Exception: pass`，出错返回 `None`
- `fmt_money` 不保留两位小数
- `created_at` 没带时区

**结构**
- 没有 `tests/`，改完没法自动验证
- 没有建表 SQL，脚本跑不起来

---

这个项目就是用来试 **「导入我的项目」** 功能的：导入后 Agent 会先自己写一批测试，
再动手修。详见仓库根目录的 `docs/操作手册.md` 第 6.7 节。

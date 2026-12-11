# 示例项目（给"导入我的项目"功能试手用）

这里放的是**长得像真实用户项目**的样本，用来验证 Agent 对"非标准化项目"的处理能力：
多级目录、跨包 import、配置、脚本、数据文件，**没有 tests/**。

| 目录 | 说明 |
|---|---|
| `inventory-service/` | 库存服务：多文件夹 + 无测试 + 埋了 10 个常见问题 |

## 怎么试

**网页版**：点顶栏「浏览文件夹并导入…」，选 `samples/inventory-service`，然后点「开始重构」。

**命令行**：

```powershell
python run.py use "samples/inventory-service"
python run.py ask "先给这个项目补一批测试，然后修掉 SQL 拼接和可变默认参数这两处"
```

## 它和内置 demo 的区别

| | 内置 demo | samples/inventory-service |
|---|---|---|
| 结构 | 单层 `legacy/` | `app/ config/ scripts/ data/` 多级 |
| 测试 | 有 10 个（甲方给的） | **没有**，要靠 Agent 自己写 |
| 导入方式 | 平铺 import | 相对导入 + `sys.path` hack |
| 能否直接跑 | 能 | 不能（缺建表 SQL） |

这就是真实项目的常态：**没有测试、跑不起来、目录还乱**。

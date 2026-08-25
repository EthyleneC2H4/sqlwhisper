# 业务术语表 (Business Glossary)

生成 SQL 时，以下映射是权威口径；问题中的业务词必须翻译为对应字段的过滤条件。

## 客户

| 业务术语 | SQL 口径 |
|---|---|
| VIP 客户 / 尊享客户 | `customers.segment = 'vip'` |
| 高级客户 | `customers.segment = 'plus'` |
| 普通客户 | `customers.segment = 'basic'` |
| 新客户（近90天注册） | `customers.signup_date >= date('now', '-90 day')` |
| 复购客户 | 同一 `customer_id` 在 orders 中出现 ≥2 次 |

## 订单

| 业务术语 | SQL 口径 |
|---|---|
| 已取消订单 | `orders.status = 'cancelled'` |
| 待发货 | `orders.status = 'pending'` |
| 已发货 | `orders.status = 'shipped'` |
| 已送达 / 已完成订单 | `orders.status = 'delivered'` |
| 有效订单 | `orders.status != 'cancelled'` |
| 订单金额 | `orders.total_amount`（已含全部明细） |
| 销售额 / 营收 | 有效订单的 `SUM(orders.total_amount)`；若按商品维度则用 `SUM(order_items.quantity * order_items.unit_price)` |
| 客单价 | 有效订单 `AVG(total_amount)` |
| 今年 / 去年 | `strftime('%Y', order_date) = strftime('%Y', 'now')` 及对应年份 |
| 每月 / 月度 | `strftime('%Y-%m', order_date)` 分组 |

## 商品

| 业务术语 | SQL 口径 |
|---|---|
| 热销商品 | 按 `SUM(order_items.quantity)` 降序的商品（限有效订单） |
| 销量 | `SUM(order_items.quantity)` |
| 库存紧张 | `products.stock < 10` |
| 缺货 | `products.stock = 0` |
| 上架时间 | `products.created_at` |

## 其他约定

- 金额保留两位小数：`ROUND(x, 2)`
- 「Top N」「前 N」→ `ORDER BY … DESC LIMIT N`
- 排名并列不要求特殊处理时按常规 ORDER BY 即可

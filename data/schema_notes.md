# 零售销售分析业务口径

## 订单主表 orders
订单主表 orders 记录每一笔销售订单，一行一单。字段 order_no 是订单号，order_date 是下单日期（格式 YYYY-MM-DD），status 是订单状态，amount 是订单实付金额（单位元）。订单总数用 COUNT(*) 统计。涉及表：orders。

## 订单状态枚举
orders.status 的取值只有三种：已完成、已取消、待发货。计算销售额、营收、GMV、客单价时，只统计 status='已完成' 的订单，已取消和待发货不计入。已完成订单数量用 COUNT(*) 加 WHERE status='已完成' 统计。涉及表：orders。

## 销售额与 GMV 口径
总销售额 / GMV / 营收 定义为 orders 表中已完成订单 amount 字段求和，SQL 写法是 SELECT ROUND(SUM(amount),2) FROM orders WHERE status='已完成'。按月统计用 substr(order_date,1,7) 分组。涉及表：orders。

## 客单价口径
客单价定义为已完成订单的平均实付金额，SQL 写法是 SELECT ROUND(AVG(amount),2) FROM orders WHERE status='已完成'。不要用全部订单算平均值，必须过滤订单状态。涉及表：orders。

## 订单明细 order_items
订单明细 order_items 记录每个订单买了哪些商品，一行一个商品。qty 是购买数量，unit_price 是成交单价，amount 是该行金额。销量用 SUM(qty) 统计，按商品汇总时要 JOIN products 表取商品名称。涉及表：order_items、products。

## 商品表 products
商品表 products 是商品维表，category 是品类（数码、家居、服饰），price 是售价，cost 是成本。按品类统计销售额需要 order_items JOIN products，关联条件 p.id = oi.product_id。涉及表：products、order_items。

## 客户表 customers
客户表 customers 记录客户信息，city 是所在城市，segment 是客户类型（企业、个人）。各城市客户数用 GROUP BY city 统计。订单通过 orders.customer_id 关联 customers.id。涉及表：customers、orders。

## 门店表 stores
门店表 stores 记录线下门店，city 是门店所在城市。订单通过 orders.store_id 关联 stores.id。涉及表：stores、orders。

## 表关联关系
orders.customer_id 指向 customers.id，orders.store_id 指向 stores.id，order_items.order_id 指向 orders.id，order_items.product_id 指向 products.id。多表查询只使用这些关联，不要臆造字段。涉及表：orders、order_items、products、customers、stores。

## 金额与日期约定
所有金额字段单位都是元，保留两位小数用 ROUND(x,2)。日期字段统一是 TEXT 类型的 YYYY-MM-DD，按月份分组用 substr(order_date,1,7)。查询默认追加 LIMIT 防止返回过多行。涉及表：orders。

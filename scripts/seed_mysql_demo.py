# -*- coding: utf-8 -*-
"""在本地 MySQL 里造一个 38 张表的零售 BI 演示库，用来测 ChatBI 的 MySQL 直连。

用法：
    python scripts/seed_mysql_demo.py                 # 建库建表灌数（库已存在会拒绝）
    python scripts/seed_mysql_demo.py --reset         # 先 DROP DATABASE 再重建
    python scripts/seed_mysql_demo.py --host 127.0.0.1 --port 3306 \
        --user root --password 123456 --database retail_bi

设计原则：
- 表名 / 字段名 / 注释都写清楚中文语义，Schema RAG 与 NL2SQL 才有东西可检索；
- 维度表 + 事实表 + 运营表分层，外键真实声明，方便测关系挖掘；
- 数据覆盖 2026-06-01 ~ 2026-11-30，量级几万行，够做同比 / 环比 / 分组聚合。
"""
from __future__ import annotations

import argparse
import random
from datetime import date, datetime, timedelta
from decimal import Decimal

import pymysql

SEED = 20261207
rng = random.Random(SEED)

DEFAULT_DB = "retail_bi"

# ---------------------------------------------------------------- DDL
DDL: list[str] = [
    # ---------------- 维度
    """
    CREATE TABLE dim_region (
      region_id   INT PRIMARY KEY           COMMENT '大区ID',
      region_name VARCHAR(20) NOT NULL      COMMENT '大区名称',
      manager     VARCHAR(20)               COMMENT '大区负责人',
      created_at  DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间'
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='销售大区维度表'
    """,
    """
    CREATE TABLE dim_city (
      city_id     INT PRIMARY KEY           COMMENT '城市ID',
      city_name   VARCHAR(30) NOT NULL      COMMENT '城市名称',
      province    VARCHAR(30) NOT NULL      COMMENT '所属省份',
      region_id   INT NOT NULL              COMMENT '所属大区ID',
      city_level  VARCHAR(10)               COMMENT '城市等级：一线/新一线/二线/三线',
      CONSTRAINT fk_city_region FOREIGN KEY (region_id) REFERENCES dim_region(region_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='城市维度表'
    """,
    """
    CREATE TABLE dim_store (
      store_id     INT PRIMARY KEY          COMMENT '门店ID',
      store_code   VARCHAR(20) NOT NULL     COMMENT '门店编码',
      store_name   VARCHAR(50) NOT NULL     COMMENT '门店名称',
      store_type   VARCHAR(10) NOT NULL     COMMENT '门店类型：直营/加盟',
      city_id      INT NOT NULL             COMMENT '所在城市ID',
      region_id    INT NOT NULL             COMMENT '所属大区ID',
      address      VARCHAR(120)             COMMENT '门店地址',
      open_date    DATE                     COMMENT '开业日期',
      area_sqm     DECIMAL(8,2)             COMMENT '营业面积（平方米）',
      status       VARCHAR(10) NOT NULL     COMMENT '门店状态：营业/装修/关闭',
      manager_name VARCHAR(20)              COMMENT '店长姓名',
      CONSTRAINT fk_store_city   FOREIGN KEY (city_id)   REFERENCES dim_city(city_id),
      CONSTRAINT fk_store_region FOREIGN KEY (region_id) REFERENCES dim_region(region_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='线下门店维度表'
    """,
    """
    CREATE TABLE dim_channel (
      channel_id   INT PRIMARY KEY          COMMENT '渠道ID',
      channel_name VARCHAR(30) NOT NULL     COMMENT '渠道名称',
      channel_type VARCHAR(10) NOT NULL     COMMENT '渠道类型：线下/线上',
      is_active    TINYINT NOT NULL DEFAULT 1 COMMENT '是否启用：1启用 0停用'
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='销售渠道维度表'
    """,
    """
    CREATE TABLE dim_customer_level (
      level_id      INT PRIMARY KEY         COMMENT '会员等级ID',
      level_name    VARCHAR(20) NOT NULL    COMMENT '等级名称：普通/银卡/金卡/黑卡',
      min_points    INT NOT NULL            COMMENT '达到该等级所需最低积分',
      discount_rate DECIMAL(3,2) NOT NULL   COMMENT '会员折扣率，如0.95表示95折'
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='会员等级维度表'
    """,
    """
    CREATE TABLE dim_customer (
      customer_id   INT PRIMARY KEY         COMMENT '客户ID',
      customer_no   VARCHAR(20) NOT NULL    COMMENT '客户编号',
      customer_name VARCHAR(30) NOT NULL    COMMENT '客户姓名',
      gender        VARCHAR(6)              COMMENT '性别：男/女/未知',
      birth_date    DATE                    COMMENT '出生日期',
      phone         VARCHAR(20)             COMMENT '手机号',
      city_id       INT                     COMMENT '常驻城市ID',
      level_id      INT NOT NULL            COMMENT '会员等级ID',
      register_date DATE NOT NULL           COMMENT '注册日期',
      points        INT NOT NULL DEFAULT 0  COMMENT '当前积分',
      is_active     TINYINT NOT NULL DEFAULT 1 COMMENT '是否活跃：1是 0否',
      CONSTRAINT fk_customer_city  FOREIGN KEY (city_id)  REFERENCES dim_city(city_id),
      CONSTRAINT fk_customer_level FOREIGN KEY (level_id) REFERENCES dim_customer_level(level_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='会员客户维度表'
    """,
    """
    CREATE TABLE dim_category (
      category_id   INT PRIMARY KEY         COMMENT '品类ID',
      category_name VARCHAR(30) NOT NULL    COMMENT '品类名称',
      parent_id     INT                     COMMENT '上级品类ID，一级品类为空',
      category_level TINYINT NOT NULL       COMMENT '品类层级：1一级 2二级',
      CONSTRAINT fk_category_parent FOREIGN KEY (parent_id) REFERENCES dim_category(category_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='商品品类维度表（两级）'
    """,
    """
    CREATE TABLE dim_brand (
      brand_id     INT PRIMARY KEY          COMMENT '品牌ID',
      brand_name   VARCHAR(40) NOT NULL     COMMENT '品牌名称',
      country      VARCHAR(20)              COMMENT '品牌所属国家',
      is_own_brand TINYINT NOT NULL DEFAULT 0 COMMENT '是否自有品牌：1是 0否'
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='品牌维度表'
    """,
    """
    CREATE TABLE dim_supplier (
      supplier_id   INT PRIMARY KEY         COMMENT '供应商ID',
      supplier_code VARCHAR(20) NOT NULL    COMMENT '供应商编码',
      supplier_name VARCHAR(60) NOT NULL    COMMENT '供应商名称',
      contact_name  VARCHAR(20)             COMMENT '联系人',
      phone         VARCHAR(20)             COMMENT '联系电话',
      city          VARCHAR(30)             COMMENT '所在城市',
      lead_time_days INT NOT NULL           COMMENT '平均备货天数',
      rating        DECIMAL(2,1)            COMMENT '供应商评级，满分5.0',
      cooperation_status VARCHAR(10)        COMMENT '合作状态：合作中/暂停'
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='供应商维度表'
    """,
    """
    CREATE TABLE dim_product (
      product_id   INT PRIMARY KEY          COMMENT '商品ID',
      sku          VARCHAR(30) NOT NULL     COMMENT 'SKU编码',
      product_name VARCHAR(80) NOT NULL     COMMENT '商品名称',
      category_id  INT NOT NULL             COMMENT '二级品类ID',
      brand_id     INT NOT NULL             COMMENT '品牌ID',
      supplier_id  INT NOT NULL             COMMENT '主供应商ID',
      list_price   DECIMAL(10,2) NOT NULL   COMMENT '吊牌价（原价）',
      cost_price   DECIMAL(10,2) NOT NULL   COMMENT '采购成本价',
      launch_date  DATE                     COMMENT '上市日期',
      season       VARCHAR(10)              COMMENT '适用季节：春季/夏季/秋季/冬季/四季',
      status       VARCHAR(10) NOT NULL     COMMENT '商品状态：在售/停售',
      CONSTRAINT fk_product_category FOREIGN KEY (category_id) REFERENCES dim_category(category_id),
      CONSTRAINT fk_product_brand    FOREIGN KEY (brand_id)    REFERENCES dim_brand(brand_id),
      CONSTRAINT fk_product_supplier FOREIGN KEY (supplier_id) REFERENCES dim_supplier(supplier_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='商品维度表（SKU级）'
    """,
    """
    CREATE TABLE dim_warehouse (
      warehouse_id   INT PRIMARY KEY        COMMENT '仓库ID',
      warehouse_code VARCHAR(20) NOT NULL   COMMENT '仓库编码',
      warehouse_name VARCHAR(40) NOT NULL   COMMENT '仓库名称',
      city_id        INT NOT NULL           COMMENT '所在城市ID',
      capacity_qty   INT                    COMMENT '设计容量（件）',
      manager_name   VARCHAR(20)            COMMENT '仓库负责人',
      CONSTRAINT fk_warehouse_city FOREIGN KEY (city_id) REFERENCES dim_city(city_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='仓库维度表'
    """,
    """
    CREATE TABLE dim_employee (
      employee_id   INT PRIMARY KEY         COMMENT '员工ID',
      employee_no   VARCHAR(20) NOT NULL    COMMENT '员工工号',
      employee_name VARCHAR(20) NOT NULL    COMMENT '员工姓名',
      store_id      INT NOT NULL            COMMENT '所属门店ID',
      role          VARCHAR(10) NOT NULL    COMMENT '岗位：店长/导购/收银员/库管',
      hire_date     DATE                    COMMENT '入职日期',
      status        VARCHAR(10)             COMMENT '在职状态：在职/离职',
      CONSTRAINT fk_employee_store FOREIGN KEY (store_id) REFERENCES dim_store(store_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='门店员工维度表'
    """,
    """
    CREATE TABLE dim_campaign (
      campaign_id   INT PRIMARY KEY         COMMENT '营销活动ID',
      campaign_name VARCHAR(60) NOT NULL    COMMENT '活动名称',
      campaign_type VARCHAR(20) NOT NULL    COMMENT '活动类型：满减/折扣/直播/新品首发/会员日',
      start_date    DATE NOT NULL           COMMENT '活动开始日期',
      end_date      DATE NOT NULL           COMMENT '活动结束日期',
      budget        DECIMAL(12,2)           COMMENT '活动预算（元）',
      channel_id    INT                     COMMENT '主要投放渠道ID',
      CONSTRAINT fk_campaign_channel FOREIGN KEY (channel_id) REFERENCES dim_channel(channel_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='营销活动维度表'
    """,
    """
    CREATE TABLE dim_coupon (
      coupon_id    INT PRIMARY KEY          COMMENT '优惠券ID',
      coupon_code  VARCHAR(30) NOT NULL     COMMENT '优惠券编码',
      coupon_name  VARCHAR(60) NOT NULL     COMMENT '优惠券名称',
      coupon_type  VARCHAR(10) NOT NULL     COMMENT '券类型：满减券/折扣券/免邮券',
      face_value   DECIMAL(10,2)            COMMENT '券面额（元）',
      min_amount   DECIMAL(10,2)            COMMENT '使用门槛金额（元）',
      campaign_id  INT                      COMMENT '关联活动ID，可为空',
      start_date   DATE NOT NULL            COMMENT '生效日期',
      end_date     DATE NOT NULL            COMMENT '失效日期',
      total_qty    INT                      COMMENT '发行总量',
      CONSTRAINT fk_coupon_campaign FOREIGN KEY (campaign_id) REFERENCES dim_campaign(campaign_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='优惠券维度表'
    """,
    """
    CREATE TABLE dim_payment_method (
      method_id   INT PRIMARY KEY           COMMENT '支付方式ID',
      method_name VARCHAR(20) NOT NULL      COMMENT '支付方式名称',
      method_type VARCHAR(10) NOT NULL      COMMENT '归类：第三方支付/银行卡/现金/储值'
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='支付方式维度表'
    """,
    """
    CREATE TABLE dim_date (
      date_key    DATE PRIMARY KEY          COMMENT '日期主键',
      stat_year   INT NOT NULL              COMMENT '年份',
      stat_quarter INT NOT NULL             COMMENT '季度：1-4',
      stat_month  INT NOT NULL              COMMENT '月份：1-12',
      month_name  VARCHAR(10) NOT NULL      COMMENT '月份中文名',
      day_of_month INT NOT NULL             COMMENT '当月第几天',
      weekday     INT NOT NULL              COMMENT '星期几：1周一 7周日',
      week_of_year INT NOT NULL             COMMENT '一年中第几周',
      is_weekend  TINYINT NOT NULL          COMMENT '是否周末：1是 0否',
      is_holiday  TINYINT NOT NULL DEFAULT 0 COMMENT '是否法定节假日：1是 0否'
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='日期维度表（2026全年）'
    """,
    # ---------------- 交易事实
    """
    CREATE TABLE fact_sales_order (
      order_id       BIGINT PRIMARY KEY     COMMENT '订单ID',
      order_no       VARCHAR(24) NOT NULL   COMMENT '订单号',
      order_date     DATE NOT NULL          COMMENT '下单日期',
      order_time     DATETIME NOT NULL      COMMENT '下单时间',
      store_id       INT NOT NULL           COMMENT '归属门店ID',
      channel_id     INT NOT NULL           COMMENT '销售渠道ID',
      customer_id    INT                    COMMENT '客户ID，散客为空',
      employee_id    INT                    COMMENT '导购员工ID，线上为空',
      campaign_id    INT                    COMMENT '参与活动ID，可为空',
      coupon_id      INT                    COMMENT '使用优惠券ID，可为空',
      order_status   VARCHAR(10) NOT NULL   COMMENT '订单状态：已完成/已取消/待发货',
      total_qty      INT NOT NULL           COMMENT '商品总件数',
      gross_amount   DECIMAL(12,2) NOT NULL COMMENT '吊牌价总额（原价）',
      discount_amount DECIMAL(12,2) NOT NULL COMMENT '优惠总额',
      net_amount     DECIMAL(12,2) NOT NULL COMMENT '实付商品金额（销售额口径）',
      shipping_fee   DECIMAL(8,2) NOT NULL DEFAULT 0 COMMENT '运费',
      UNIQUE KEY uk_order_no (order_no),
      KEY idx_order_date (order_date),
      KEY idx_order_store (store_id),
      KEY idx_order_channel (channel_id),
      CONSTRAINT fk_order_store    FOREIGN KEY (store_id)    REFERENCES dim_store(store_id),
      CONSTRAINT fk_order_channel  FOREIGN KEY (channel_id)  REFERENCES dim_channel(channel_id),
      CONSTRAINT fk_order_customer FOREIGN KEY (customer_id) REFERENCES dim_customer(customer_id),
      CONSTRAINT fk_order_employee FOREIGN KEY (employee_id) REFERENCES dim_employee(employee_id),
      CONSTRAINT fk_order_campaign FOREIGN KEY (campaign_id) REFERENCES dim_campaign(campaign_id),
      CONSTRAINT fk_order_coupon   FOREIGN KEY (coupon_id)   REFERENCES dim_coupon(coupon_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='销售订单事实表（订单头）'
    """,
    """
    CREATE TABLE fact_sales_order_item (
      item_id       BIGINT PRIMARY KEY      COMMENT '订单明细ID',
      order_id      BIGINT NOT NULL         COMMENT '订单ID',
      product_id    INT NOT NULL            COMMENT '商品ID',
      qty           INT NOT NULL            COMMENT '购买数量',
      list_price    DECIMAL(10,2) NOT NULL  COMMENT '吊牌单价',
      unit_price    DECIMAL(10,2) NOT NULL  COMMENT '成交单价（优惠前）',
      discount_amount DECIMAL(10,2) NOT NULL COMMENT '该行优惠金额',
      net_amount    DECIMAL(12,2) NOT NULL  COMMENT '该行实付金额',
      cost_amount   DECIMAL(12,2) NOT NULL  COMMENT '该行成本金额',
      is_gift       TINYINT NOT NULL DEFAULT 0 COMMENT '是否赠品：1是 0否',
      KEY idx_item_order (order_id),
      KEY idx_item_product (product_id),
      CONSTRAINT fk_item_order   FOREIGN KEY (order_id)   REFERENCES fact_sales_order(order_id),
      CONSTRAINT fk_item_product FOREIGN KEY (product_id) REFERENCES dim_product(product_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='销售订单明细事实表（商品行级）'
    """,
    """
    CREATE TABLE fact_return_order (
      return_id     BIGINT PRIMARY KEY      COMMENT '退货单ID',
      return_no     VARCHAR(24) NOT NULL    COMMENT '退货单号',
      order_id      BIGINT NOT NULL         COMMENT '原订单ID',
      return_date   DATE NOT NULL           COMMENT '退货日期',
      store_id      INT NOT NULL            COMMENT '受理门店ID',
      customer_id   INT                     COMMENT '客户ID',
      return_reason VARCHAR(30)             COMMENT '退货原因：尺码不合/质量问题/不喜欢/发错货/其他',
      refund_amount DECIMAL(12,2) NOT NULL  COMMENT '退款金额',
      refund_status VARCHAR(10) NOT NULL    COMMENT '退款状态：已退款/处理中/已拒绝',
      UNIQUE KEY uk_return_no (return_no),
      KEY idx_return_date (return_date),
      CONSTRAINT fk_return_order    FOREIGN KEY (order_id)    REFERENCES fact_sales_order(order_id),
      CONSTRAINT fk_return_store    FOREIGN KEY (store_id)    REFERENCES dim_store(store_id),
      CONSTRAINT fk_return_customer FOREIGN KEY (customer_id) REFERENCES dim_customer(customer_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='退货单事实表'
    """,
    """
    CREATE TABLE fact_return_item (
      return_item_id BIGINT PRIMARY KEY     COMMENT '退货明细ID',
      return_id      BIGINT NOT NULL        COMMENT '退货单ID',
      product_id     INT NOT NULL           COMMENT '商品ID',
      qty            INT NOT NULL           COMMENT '退货数量',
      refund_amount  DECIMAL(12,2) NOT NULL COMMENT '退款金额',
      item_condition VARCHAR(20)            COMMENT '商品状态：未拆封/已拆封/有瑕疵',
      KEY idx_ritem_return (return_id),
      CONSTRAINT fk_ritem_return  FOREIGN KEY (return_id)  REFERENCES fact_return_order(return_id),
      CONSTRAINT fk_ritem_product FOREIGN KEY (product_id) REFERENCES dim_product(product_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='退货明细事实表'
    """,
    """
    CREATE TABLE fact_payment (
      payment_id   BIGINT PRIMARY KEY       COMMENT '支付流水ID',
      payment_no   VARCHAR(24) NOT NULL     COMMENT '支付流水号',
      order_id     BIGINT NOT NULL          COMMENT '订单ID',
      method_id    INT NOT NULL             COMMENT '支付方式ID',
      pay_amount   DECIMAL(12,2) NOT NULL   COMMENT '支付金额',
      pay_time     DATETIME NOT NULL        COMMENT '支付时间',
      pay_status   VARCHAR(10) NOT NULL     COMMENT '支付状态：成功/失败/已退款',
      KEY idx_pay_order (order_id),
      CONSTRAINT fk_pay_order  FOREIGN KEY (order_id)  REFERENCES fact_sales_order(order_id),
      CONSTRAINT fk_pay_method FOREIGN KEY (method_id) REFERENCES dim_payment_method(method_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='支付流水事实表'
    """,
    """
    CREATE TABLE fact_shipment (
      shipment_id  BIGINT PRIMARY KEY       COMMENT '发货单ID',
      shipment_no  VARCHAR(24) NOT NULL     COMMENT '发货单号',
      order_id     BIGINT NOT NULL          COMMENT '订单ID',
      warehouse_id INT NOT NULL             COMMENT '发货仓库ID',
      ship_date    DATE NOT NULL            COMMENT '发货日期',
      receive_date DATE                     COMMENT '签收日期，未签收为空',
      logistics_company VARCHAR(30)         COMMENT '物流公司',
      freight      DECIMAL(8,2)             COMMENT '运费',
      status       VARCHAR(10) NOT NULL     COMMENT '物流状态：已发货/运输中/已签收',
      KEY idx_ship_order (order_id),
      CONSTRAINT fk_ship_order     FOREIGN KEY (order_id)     REFERENCES fact_sales_order(order_id),
      CONSTRAINT fk_ship_warehouse FOREIGN KEY (warehouse_id) REFERENCES dim_warehouse(warehouse_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='发货物流事实表'
    """,
    """
    CREATE TABLE fact_inventory_snapshot (
      snapshot_id   BIGINT PRIMARY KEY      COMMENT '库存快照ID',
      snap_date     DATE NOT NULL           COMMENT '快照日期（每周日）',
      product_id    INT NOT NULL            COMMENT '商品ID',
      warehouse_id  INT NOT NULL            COMMENT '仓库ID',
      on_hand_qty   INT NOT NULL            COMMENT '在库数量',
      available_qty INT NOT NULL            COMMENT '可售数量',
      locked_qty    INT NOT NULL            COMMENT '锁定数量',
      unit_cost     DECIMAL(10,2) NOT NULL  COMMENT '库存单位成本',
      UNIQUE KEY uk_snap (snap_date, product_id, warehouse_id),
      KEY idx_snap_date (snap_date),
      CONSTRAINT fk_snap_product   FOREIGN KEY (product_id)   REFERENCES dim_product(product_id),
      CONSTRAINT fk_snap_warehouse FOREIGN KEY (warehouse_id) REFERENCES dim_warehouse(warehouse_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='库存周快照事实表'
    """,
    """
    CREATE TABLE fact_inventory_movement (
      movement_id  BIGINT PRIMARY KEY      COMMENT '库存流水ID',
      move_date    DATE NOT NULL            COMMENT '发生日期',
      product_id   INT NOT NULL             COMMENT '商品ID',
      warehouse_id INT NOT NULL             COMMENT '仓库ID',
      move_type    VARCHAR(20) NOT NULL     COMMENT '变动类型：采购入库/销售出库/退货入库/调拨入库/调拨出库/盘亏',
      qty_change   INT NOT NULL             COMMENT '变动数量，入库为正、出库为负',
      ref_no       VARCHAR(30)              COMMENT '关联单号',
      operator     VARCHAR(20)              COMMENT '操作人',
      KEY idx_move_date (move_date),
      CONSTRAINT fk_move_product   FOREIGN KEY (product_id)   REFERENCES dim_product(product_id),
      CONSTRAINT fk_move_warehouse FOREIGN KEY (warehouse_id) REFERENCES dim_warehouse(warehouse_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='库存变动流水事实表'
    """,
    """
    CREATE TABLE fact_purchase_order (
      po_id        BIGINT PRIMARY KEY       COMMENT '采购单ID',
      po_no        VARCHAR(24) NOT NULL     COMMENT '采购单号',
      supplier_id  INT NOT NULL             COMMENT '供应商ID',
      warehouse_id INT NOT NULL             COMMENT '收货仓库ID',
      order_date   DATE NOT NULL            COMMENT '下单日期',
      expected_date DATE                    COMMENT '预计到货日期',
      receive_date DATE                     COMMENT '实际到货日期',
      status       VARCHAR(10) NOT NULL     COMMENT '采购状态：待收货/部分收货/已完成/已取消',
      total_amount DECIMAL(12,2) NOT NULL   COMMENT '采购总金额',
      UNIQUE KEY uk_po_no (po_no),
      KEY idx_po_date (order_date),
      CONSTRAINT fk_po_supplier  FOREIGN KEY (supplier_id)  REFERENCES dim_supplier(supplier_id),
      CONSTRAINT fk_po_warehouse FOREIGN KEY (warehouse_id) REFERENCES dim_warehouse(warehouse_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='采购订单事实表'
    """,
    """
    CREATE TABLE fact_purchase_order_item (
      po_item_id BIGINT PRIMARY KEY         COMMENT '采购明细ID',
      po_id      BIGINT NOT NULL            COMMENT '采购单ID',
      product_id INT NOT NULL               COMMENT '商品ID',
      qty        INT NOT NULL               COMMENT '采购数量',
      unit_cost  DECIMAL(10,2) NOT NULL     COMMENT '采购单价',
      amount     DECIMAL(12,2) NOT NULL     COMMENT '采购金额',
      KEY idx_poi_po (po_id),
      CONSTRAINT fk_poi_po      FOREIGN KEY (po_id)      REFERENCES fact_purchase_order(po_id),
      CONSTRAINT fk_poi_product FOREIGN KEY (product_id) REFERENCES dim_product(product_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='采购订单明细事实表'
    """,
    """
    CREATE TABLE fact_price_change (
      change_id    BIGINT PRIMARY KEY       COMMENT '调价记录ID',
      product_id   INT NOT NULL             COMMENT '商品ID',
      change_date  DATE NOT NULL            COMMENT '调价日期',
      old_price    DECIMAL(10,2) NOT NULL   COMMENT '调整前价格',
      new_price    DECIMAL(10,2) NOT NULL   COMMENT '调整后价格',
      change_reason VARCHAR(20)             COMMENT '调价原因：促销/成本上涨/清库存/常规调价',
      operator     VARCHAR(20)              COMMENT '操作人',
      KEY idx_change_date (change_date),
      CONSTRAINT fk_change_product FOREIGN KEY (product_id) REFERENCES dim_product(product_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='商品调价记录事实表'
    """,
    """
    CREATE TABLE fact_customer_visit (
      visit_id      BIGINT PRIMARY KEY      COMMENT '客流记录ID',
      visit_date    DATE NOT NULL           COMMENT '日期',
      store_id      INT NOT NULL            COMMENT '门店ID',
      channel_id    INT NOT NULL            COMMENT '渠道ID',
      visitor_count INT NOT NULL            COMMENT '客流人数（进店人数）',
      enter_count   INT NOT NULL            COMMENT '进店人数',
      deal_count    INT NOT NULL            COMMENT '成交人数',
      deal_amount   DECIMAL(12,2) NOT NULL  COMMENT '当日成交金额',
      UNIQUE KEY uk_visit (visit_date, store_id),
      KEY idx_visit_date (visit_date),
      CONSTRAINT fk_visit_store   FOREIGN KEY (store_id)   REFERENCES dim_store(store_id),
      CONSTRAINT fk_visit_channel FOREIGN KEY (channel_id) REFERENCES dim_channel(channel_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='门店客流事实表（日粒度）'
    """,
    """
    CREATE TABLE fact_campaign_response (
      response_id  BIGINT PRIMARY KEY       COMMENT '活动响应ID',
      campaign_id  INT NOT NULL             COMMENT '活动ID',
      customer_id  INT NOT NULL             COMMENT '客户ID',
      response_date DATE NOT NULL           COMMENT '触达日期',
      channel_id   INT NOT NULL             COMMENT '触达渠道ID',
      is_click     TINYINT NOT NULL DEFAULT 0 COMMENT '是否点击：1是 0否',
      is_convert   TINYINT NOT NULL DEFAULT 0 COMMENT '是否转化下单：1是 0否',
      order_id     BIGINT                   COMMENT '转化订单ID，可为空',
      KEY idx_resp_campaign (campaign_id),
      CONSTRAINT fk_resp_campaign FOREIGN KEY (campaign_id) REFERENCES dim_campaign(campaign_id),
      CONSTRAINT fk_resp_customer FOREIGN KEY (customer_id) REFERENCES dim_customer(customer_id),
      CONSTRAINT fk_resp_channel  FOREIGN KEY (channel_id)  REFERENCES dim_channel(channel_id),
      CONSTRAINT fk_resp_order    FOREIGN KEY (order_id)    REFERENCES fact_sales_order(order_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='营销活动触达与转化事实表'
    """,
    """
    CREATE TABLE fact_supplier_delivery (
      delivery_id  BIGINT PRIMARY KEY       COMMENT '到货单ID',
      po_id        BIGINT NOT NULL          COMMENT '采购单ID',
      supplier_id  INT NOT NULL             COMMENT '供应商ID',
      delivery_date DATE NOT NULL           COMMENT '到货日期',
      delivery_qty INT NOT NULL             COMMENT '到货数量',
      qualified_qty INT NOT NULL            COMMENT '合格数量',
      delay_days   INT NOT NULL DEFAULT 0   COMMENT '延迟天数，0表示准时',
      KEY idx_delivery_date (delivery_date),
      CONSTRAINT fk_delivery_po       FOREIGN KEY (po_id)       REFERENCES fact_purchase_order(po_id),
      CONSTRAINT fk_delivery_supplier FOREIGN KEY (supplier_id) REFERENCES dim_supplier(supplier_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='供应商到货事实表'
    """,
    # ---------------- 运营 / 服务
    """
    CREATE TABLE ops_stocktake (
      stocktake_id  BIGINT PRIMARY KEY      COMMENT '盘点单ID',
      stocktake_no  VARCHAR(24) NOT NULL    COMMENT '盘点单号',
      warehouse_id  INT NOT NULL            COMMENT '盘点仓库ID',
      stocktake_date DATE NOT NULL          COMMENT '盘点日期',
      status        VARCHAR(10) NOT NULL    COMMENT '盘点状态：进行中/已完成',
      diff_qty      INT NOT NULL DEFAULT 0  COMMENT '盘盈盘亏总数量，正为盘盈',
      loss_amount   DECIMAL(12,2) NOT NULL DEFAULT 0 COMMENT '盘亏金额',
      CONSTRAINT fk_stocktake_warehouse FOREIGN KEY (warehouse_id) REFERENCES dim_warehouse(warehouse_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='库存盘点单表'
    """,
    """
    CREATE TABLE ops_stocktake_item (
      stocktake_item_id BIGINT PRIMARY KEY  COMMENT '盘点明细ID',
      stocktake_id BIGINT NOT NULL          COMMENT '盘点单ID',
      product_id   INT NOT NULL             COMMENT '商品ID',
      book_qty     INT NOT NULL             COMMENT '账面数量',
      actual_qty   INT NOT NULL             COMMENT '实盘数量',
      diff_qty     INT NOT NULL             COMMENT '差异数量',
      CONSTRAINT fk_sti_stocktake FOREIGN KEY (stocktake_id) REFERENCES ops_stocktake(stocktake_id),
      CONSTRAINT fk_sti_product   FOREIGN KEY (product_id)   REFERENCES dim_product(product_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='库存盘点明细表'
    """,
    """
    CREATE TABLE ops_transfer (
      transfer_id  BIGINT PRIMARY KEY       COMMENT '调拨单ID',
      transfer_no  VARCHAR(24) NOT NULL     COMMENT '调拨单号',
      from_warehouse_id INT NOT NULL        COMMENT '调出仓库ID',
      to_warehouse_id   INT NOT NULL        COMMENT '调入仓库ID',
      transfer_date DATE NOT NULL           COMMENT '调拨日期',
      total_qty    INT NOT NULL             COMMENT '调拨总件数',
      status       VARCHAR(10) NOT NULL     COMMENT '调拨状态：待发出/在途/已入库',
      CONSTRAINT fk_transfer_from FOREIGN KEY (from_warehouse_id) REFERENCES dim_warehouse(warehouse_id),
      CONSTRAINT fk_transfer_to   FOREIGN KEY (to_warehouse_id)   REFERENCES dim_warehouse(warehouse_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='仓间调拨单表'
    """,
    """
    CREATE TABLE crm_ticket (
      ticket_id    BIGINT PRIMARY KEY       COMMENT '工单ID',
      ticket_no    VARCHAR(24) NOT NULL     COMMENT '工单号',
      customer_id  INT NOT NULL             COMMENT '客户ID',
      order_id     BIGINT                   COMMENT '关联订单ID，可为空',
      created_at   DATETIME NOT NULL        COMMENT '创建时间',
      category     VARCHAR(10) NOT NULL     COMMENT '工单分类：物流/质量/退款/咨询/投诉',
      priority     VARCHAR(6) NOT NULL      COMMENT '优先级：低/中/高',
      status       VARCHAR(10) NOT NULL     COMMENT '工单状态：待处理/处理中/已解决/已关闭',
      handle_hours DECIMAL(5,2)             COMMENT '处理时长（小时）',
      satisfaction TINYINT                  COMMENT '满意度评分1-5',
      KEY idx_ticket_created (created_at),
      CONSTRAINT fk_ticket_customer FOREIGN KEY (customer_id) REFERENCES dim_customer(customer_id),
      CONSTRAINT fk_ticket_order    FOREIGN KEY (order_id)    REFERENCES fact_sales_order(order_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='客服工单表'
    """,
    """
    CREATE TABLE crm_review (
      review_id    BIGINT PRIMARY KEY       COMMENT '评价ID',
      product_id   INT NOT NULL             COMMENT '商品ID',
      order_id     BIGINT NOT NULL          COMMENT '订单ID',
      customer_id  INT NOT NULL             COMMENT '客户ID',
      rating       TINYINT NOT NULL         COMMENT '评分1-5',
      content      VARCHAR(200)             COMMENT '评价内容',
      review_date  DATE NOT NULL            COMMENT '评价日期',
      sentiment    VARCHAR(6) NOT NULL      COMMENT '情感倾向：正面/中性/负面',
      KEY idx_review_date (review_date),
      CONSTRAINT fk_review_product  FOREIGN KEY (product_id)  REFERENCES dim_product(product_id),
      CONSTRAINT fk_review_order    FOREIGN KEY (order_id)    REFERENCES fact_sales_order(order_id),
      CONSTRAINT fk_review_customer FOREIGN KEY (customer_id) REFERENCES dim_customer(customer_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='商品评价表'
    """,
    """
    CREATE TABLE hr_schedule (
      schedule_id  BIGINT PRIMARY KEY       COMMENT '排班ID',
      employee_id  INT NOT NULL             COMMENT '员工ID',
      store_id     INT NOT NULL             COMMENT '门店ID',
      work_date    DATE NOT NULL            COMMENT '排班日期',
      shift        VARCHAR(10) NOT NULL     COMMENT '班次：早班/中班/晚班',
      work_hours   DECIMAL(4,1) NOT NULL    COMMENT '当班工时',
      KEY idx_sched_date (work_date),
      CONSTRAINT fk_sched_employee FOREIGN KEY (employee_id) REFERENCES dim_employee(employee_id),
      CONSTRAINT fk_sched_store    FOREIGN KEY (store_id)    REFERENCES dim_store(store_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='员工排班表'
    """,
    """
    CREATE TABLE fin_store_expense (
      expense_id   BIGINT PRIMARY KEY       COMMENT '费用记录ID',
      store_id     INT NOT NULL             COMMENT '门店ID',
      stat_month   CHAR(7) NOT NULL         COMMENT '统计月份，格式YYYY-MM',
      rent_amount  DECIMAL(12,2) NOT NULL   COMMENT '租金（元）',
      labor_amount DECIMAL(12,2) NOT NULL   COMMENT '人力成本（元）',
      utility_amount DECIMAL(12,2) NOT NULL COMMENT '水电物业（元）',
      marketing_amount DECIMAL(12,2) NOT NULL COMMENT '营销费用（元）',
      other_amount DECIMAL(12,2) NOT NULL   COMMENT '其他费用（元）',
      total_amount DECIMAL(12,2) NOT NULL   COMMENT '费用合计（元）',
      UNIQUE KEY uk_expense (store_id, stat_month),
      CONSTRAINT fk_expense_store FOREIGN KEY (store_id) REFERENCES dim_store(store_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='门店月度费用表'
    """,
    """
    CREATE TABLE ops_store_target (
      target_id    BIGINT PRIMARY KEY       COMMENT '目标ID',
      store_id     INT NOT NULL             COMMENT '门店ID',
      stat_month   CHAR(7) NOT NULL         COMMENT '目标月份，格式YYYY-MM',
      target_amount DECIMAL(12,2) NOT NULL  COMMENT '月度销售目标（元）',
      target_orders INT NOT NULL            COMMENT '月度订单目标（单）',
      target_new_customers INT NOT NULL     COMMENT '月度新客目标（人）',
      UNIQUE KEY uk_target (store_id, stat_month),
      CONSTRAINT fk_target_store FOREIGN KEY (store_id) REFERENCES dim_store(store_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='门店月度经营目标表'
    """,
]

# ---------------------------------------------------------------- 基础字典
REGIONS = ["华东", "华南", "华北", "西南", "华中"]
CITIES = [
    ("上海", "上海", 1, "一线"), ("杭州", "浙江", 1, "新一线"),
    ("南京", "江苏", 1, "新一线"), ("苏州", "江苏", 1, "二线"),
    ("广州", "广东", 2, "一线"), ("深圳", "广东", 2, "一线"),
    ("东莞", "广东", 2, "二线"), ("厦门", "福建", 2, "二线"),
    ("北京", "北京", 3, "一线"), ("天津", "天津", 3, "新一线"),
    ("济南", "山东", 3, "二线"), ("青岛", "山东", 3, "新一线"),
    ("成都", "四川", 4, "新一线"), ("重庆", "重庆", 4, "一线"),
    ("昆明", "云南", 4, "二线"), ("贵阳", "贵州", 4, "三线"),
    ("武汉", "湖北", 5, "新一线"), ("长沙", "湖南", 5, "新一线"),
    ("郑州", "河南", 5, "新一线"), ("南昌", "江西", 5, "二线"),
]
CHANNELS = [("线下门店", "线下"), ("小程序商城", "线上"), ("天猫旗舰店", "线上"),
            ("京东自营", "线上"), ("抖音直播", "线上")]
LEVELS = [("普通会员", 0, 1.00), ("银卡会员", 1000, 0.98),
          ("金卡会员", 5000, 0.95), ("黑卡会员", 20000, 0.90)]
PAY_METHODS = [("微信支付", "第三方支付"), ("支付宝", "第三方支付"),
               ("银行卡", "银行卡"), ("现金", "现金"), ("储值卡", "储值")]
CATEGORIES = [
    ("服装鞋包", None, 1), ("男装", "服装鞋包", 2), ("女装", "服装鞋包", 2),
    ("童装", "服装鞋包", 2), ("运动户外", None, 1), ("运动鞋", "运动户外", 2),
    ("户外装备", "运动户外", 2), ("美妆个护", None, 1), ("护肤", "美妆个护", 2),
    ("彩妆", "美妆个护", 2), ("家居生活", None, 1), ("家纺", "家居生活", 2),
    ("厨具", "家居生活", 2), ("数码家电", None, 1), ("小家电", "数码家电", 2),
    ("食品饮料", None, 1), ("零食", "食品饮料", 2), ("饮品", "食品饮料", 2),
]
BRANDS = [("澄野", "中国", 1), ("MOLIN", "法国", 0), ("NorthPeak", "美国", 0),
          ("云织", "中国", 1), ("LUMI", "日本", 0), ("步野", "中国", 0),
          ("Harbor", "英国", 0), ("拾味", "中国", 1), ("KINDLEAF", "德国", 0),
          ("青禾", "中国", 0), ("Aster", "意大利", 0), ("小满", "中国", 1),
          ("VITO", "意大利", 0), ("森屿", "中国", 0), ("TastyGo", "泰国", 0)]
SUPPLIERS = [
    ("杭州云仓供应链有限公司", "杭州", 7, 4.6), ("广州南方服饰实业有限公司", "广州", 10, 4.2),
    ("上海甄品贸易有限公司", "上海", 5, 4.8), ("深圳数码优选科技有限公司", "深圳", 12, 4.0),
    ("成都蜀锦家纺有限公司", "成都", 9, 4.3), ("苏州锦绣服饰有限公司", "苏州", 8, 4.5),
    ("北京京选食品有限公司", "北京", 6, 4.1), ("厦门海丝美妆有限公司", "厦门", 15, 3.9),
    ("青岛蓝海日化有限公司", "青岛", 11, 4.4), ("武汉长江百货供应链有限公司", "武汉", 9, 4.0),
    ("长沙湘江鞋业有限公司", "长沙", 13, 3.8), ("郑州中原食品有限公司", "郑州", 8, 4.2),
]
PRODUCT_WORDS = {
    "男装": ["商务衬衫", "休闲夹克", "纯棉POLO衫", "直筒西裤", "针织开衫"],
    "女装": ["真丝连衣裙", "通勤西装", "高腰阔腿裤", "羊毛针织衫", "风衣外套"],
    "童装": ["儿童卫衣", "男童运动裤", "女童公主裙", "儿童羽绒服", "亲子T恤"],
    "运动鞋": ["轻量跑鞋", "缓震篮球鞋", "休闲板鞋", "户外徒步鞋", "训练鞋"],
    "户外装备": ["双肩登山包", "三季睡袋", "折叠露营椅", "防风冲锋衣", "登山杖"],
    "护肤": ["修护精华液", "氨基酸洁面", "保湿面霜", "防晒乳", "舒缓面膜"],
    "彩妆": ["丝绒口红", "持妆粉底液", "大地色眼影盘", "防水眉笔", "定妆散粉"],
    "家纺": ["全棉四件套", "羽绒被", "乳胶枕", "法兰绒毯", "凉感席"],
    "厨具": ["不粘炒锅", "陶瓷餐具套装", "保温杯", "厨房刀具五件套", "电煮锅"],
    "小家电": ["无线吸尘器", "空气炸锅", "桌面加湿器", "电动牙刷", "便携榨汁杯"],
    "零食": ["混合坚果礼盒", "海盐苏打饼干", "冻干水果干", "黑巧克力", "肉脯组合"],
    "饮品": ["冷萃咖啡液", "茉莉花茶", "气泡水整箱", "燕麦奶", "电解质饮料"],
}
PRICE_RANGE = {
    "男装": (199, 899), "女装": (259, 1299), "童装": (99, 499),
    "运动鞋": (299, 999), "户外装备": (159, 1599), "护肤": (89, 699),
    "彩妆": (59, 399), "家纺": (199, 1299), "厨具": (69, 899),
    "小家电": (199, 1999), "零食": (29, 199), "饮品": (19, 129),
}
RETURN_REASONS = ["尺码不合", "质量问题", "不喜欢", "发错货", "其他"]
LOGISTICS = ["顺丰速运", "中通快递", "京东物流", "圆通速递", "德邦物流"]


def d(value: str) -> date:
    return date.fromisoformat(value)


def money(x: float) -> Decimal:
    return Decimal(f"{x:.2f}")


def build_rows():
    """生成全部待插入数据，返回 {表名: (列名列表, 行列表)}。"""
    data: dict[str, tuple[list[str], list[list]]] = {}

    # ---------------- 维度
    data["dim_region"] = (["region_id", "region_name", "manager"], [
        [i + 1, name, f"负责人{i + 1}"] for i, name in enumerate(REGIONS)
    ])

    city_rows = []
    for i, (name, province, region_id, level) in enumerate(CITIES):
        city_rows.append([i + 1, name, province, region_id, level])
    data["dim_city"] = (["city_id", "city_name", "province", "region_id", "city_level"], city_rows)

    store_rows = []
    for i in range(24):
        city_id = i % 20 + 1
        city_name = CITIES[city_id - 1][0]
        region_id = CITIES[city_id - 1][2]
        store_type = "直营" if i % 3 else "加盟"
        store_rows.append([
            i + 1, f"S{store_type[:1]}{city_id:02d}{i % 3 + 1:02d}",
            f"{city_name}{'万象城' if i % 2 == 0 else '印象城'}店",
            store_type, city_id, region_id,
            f"{city_name}市核心商圈{i + 1}号", d("2019-03-01") + timedelta(days=90 * (i % 20)),
            round(rng.uniform(180, 620), 2), "营业" if i < 22 else "装修", f"店长{i + 1:02d}",
        ])
    data["dim_store"] = (["store_id", "store_code", "store_name", "store_type", "city_id",
                          "region_id", "address", "open_date", "area_sqm", "status",
                          "manager_name"], store_rows)

    data["dim_channel"] = (["channel_id", "channel_name", "channel_type", "is_active"],
                           [[i + 1, n, t, 1] for i, (n, t) in enumerate(CHANNELS)])

    data["dim_customer_level"] = (["level_id", "level_name", "min_points", "discount_rate"],
                                  [[i + 1, n, p, r] for i, (n, p, r) in enumerate(LEVELS)])

    data["dim_category"] = (["category_id", "category_name", "parent_id", "category_level"], [])
    cat_ids: dict[str, int] = {}
    cat_rows = []
    next_id = 1
    for name, parent, level in CATEGORIES:
        cat_ids[name] = next_id
        cat_rows.append([next_id, name, cat_ids.get(parent) if parent else None, level])
        next_id += 1
    data["dim_category"][1].extend(cat_rows)

    data["dim_brand"] = (["brand_id", "brand_name", "country", "is_own_brand"],
                         [[i + 1, n, c, own] for i, (n, c, own) in enumerate(BRANDS)])

    data["dim_supplier"] = (["supplier_id", "supplier_code", "supplier_name", "contact_name",
                             "phone", "city", "lead_time_days", "rating", "cooperation_status"], [
        [i + 1, f"SUP{i + 1:03d}", name, f"联系人{i + 1}", f"1380000{i + 1:04d}",
         city, lead, rating, "合作中" if i < 11 else "暂停"]
        for i, (name, city, lead, rating) in enumerate(SUPPLIERS)
    ])

    leaf_categories = [n for n, p, lv in CATEGORIES if lv == 2]
    product_rows = []
    for i in range(200):
        cat = leaf_categories[i % len(leaf_categories)]
        brand_id = i % len(BRANDS) + 1
        supplier_id = i % len(SUPPLIERS) + 1
        low, high = PRICE_RANGE[cat]
        price = round(rng.uniform(low, high), 2)
        cost = round(price * rng.uniform(0.42, 0.62), 2)
        word = PRODUCT_WORDS[cat][i % 5]
        product_rows.append([
            i + 1, f"SKU{i + 1:05d}", f"{BRANDS[brand_id - 1][0]} {word} {2026}款",
            cat_ids[cat], brand_id, supplier_id, price, cost,
            d("2025-01-01") + timedelta(days=rng.randint(0, 500)),
            rng.choice(["春季", "夏季", "秋季", "冬季", "四季"]),
            "在售" if i < 190 else "停售",
        ])
    data["dim_product"] = (["product_id", "sku", "product_name", "category_id", "brand_id",
                            "supplier_id", "list_price", "cost_price", "launch_date",
                            "season", "status"], product_rows)

    warehouse_cities = [1, 5, 9, 13]
    data["dim_warehouse"] = (["warehouse_id", "warehouse_code", "warehouse_name", "city_id",
                              "capacity_qty", "manager_name"], [
        [i + 1, f"WH{i + 1:03d}", f"{CITIES[c - 1][0]}中心仓", c,
         rng.randint(50000, 120000), f"仓管{i + 1}"]
        for i, c in enumerate(warehouse_cities)
    ])

    employee_rows = []
    roles = ["店长", "导购", "导购", "收银员", "库管"]
    eid = 1
    for store_id in range(1, 25):
        for k in range(3):
            employee_rows.append([
                eid, f"E{eid:04d}", f"员工{eid:03d}", store_id,
                roles[(store_id + k) % len(roles)],
                d("2021-01-01") + timedelta(days=rng.randint(0, 1800)),
                "在职" if rng.random() > 0.05 else "离职",
            ])
            eid += 1
    data["dim_employee"] = (["employee_id", "employee_no", "employee_name", "store_id",
                             "role", "hire_date", "status"], employee_rows)
    store_employees: dict[int, list[int]] = {}
    for row in employee_rows:
        store_employees.setdefault(row[3], []).append(row[0])

    campaign_names = ["618年中大促", "夏日清凉节", "会员日·8月", "开学季", "中秋礼遇",
                      "国庆黄金周", "双11预热", "双11狂欢", "黑五海淘", "冬季新品发布",
                      "直播间宠粉日", "年末清仓"]
    campaign_rows = []
    for i, name in enumerate(campaign_names):
        start = d("2026-06-01") + timedelta(days=i * 15)
        campaign_rows.append([
            i + 1, name, ["满减", "折扣", "直播", "新品首发", "会员日"][i % 5],
            start, start + timedelta(days=7 + i % 5),
            round(rng.uniform(50000, 500000), 2), i % 5 + 1,
        ])
    data["dim_campaign"] = (["campaign_id", "campaign_name", "campaign_type", "start_date",
                             "end_date", "budget", "channel_id"], campaign_rows)

    coupon_rows = []
    for i in range(20):
        ctype = ["满减券", "折扣券", "免邮券"][i % 3]
        campaign_id = i % 12 + 1
        start = d("2026-06-01") + timedelta(days=(i % 12) * 15)
        coupon_rows.append([
            i + 1, f"CP{i + 1:04d}", f"{['满300减50', '满500减100', '9折', '95折', '免邮'][i % 5]}券",
            ctype,
            50 if i % 2 == 0 else 0, 300 if i % 2 == 0 else 0,
            campaign_id, start, start + timedelta(days=10), rng.randint(1000, 20000),
        ])
    data["dim_coupon"] = (["coupon_id", "coupon_code", "coupon_name", "coupon_type",
                           "face_value", "min_amount", "campaign_id", "start_date",
                           "end_date", "total_qty"], coupon_rows)

    data["dim_payment_method"] = (["method_id", "method_name", "method_type"],
                                  [[i + 1, n, t] for i, (n, t) in enumerate(PAY_METHODS)])

    date_rows = []
    cur = d("2026-01-01")
    end = d("2026-12-31")
    while cur <= end:
        date_rows.append([
            cur, cur.year, (cur.month - 1) // 3 + 1, cur.month, f"{cur.month}月",
            cur.day, cur.isoweekday(), cur.isocalendar()[1],
            1 if cur.isoweekday() >= 6 else 0, 0,
        ])
        cur += timedelta(days=1)
    data["dim_date"] = (["date_key", "stat_year", "stat_quarter", "stat_month", "month_name",
                         "day_of_month", "weekday", "week_of_year", "is_weekend",
                         "is_holiday"], date_rows)

    customer_rows = []
    surnames = list("赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜")
    for i in range(800):
        level_id = rng.choices([1, 2, 3, 4], weights=[55, 28, 13, 4])[0]
        customer_rows.append([
            i + 1, f"C{i + 1:06d}", f"{rng.choice(surnames)}{rng.choice('伟芳娜敏静磊洋勇艳杰')}",
            rng.choice(["男", "女", "未知"]),
            d("1970-01-01") + timedelta(days=rng.randint(0, 12000)),
            f"139{rng.randint(10000000, 99999999)}",
            rng.randint(1, 20), level_id,
            d("2024-01-01") + timedelta(days=rng.randint(0, 900)),
            rng.randint(0, 30000),
            1 if rng.random() > 0.12 else 0,
        ])
    data["dim_customer"] = (["customer_id", "customer_no", "customer_name", "gender",
                             "birth_date", "phone", "city_id", "level_id", "register_date",
                             "points", "is_active"], customer_rows)

    # ---------------- 订单
    order_rows, item_rows, payment_rows, shipment_rows = [], [], [], []
    completed_orders: list[tuple[int, int, date, int, list[int]]] = []
    start_day, end_day = d("2026-06-01"), d("2026-11-30")
    span = (end_day - start_day).days + 1
    order_id = 0
    item_id = 0
    payment_id = 0
    shipment_id = 0
    for _ in range(12000):
        order_id += 1
        offset = rng.randint(0, span - 1)
        day = start_day + timedelta(days=offset)
        # 周末客流更高，订单也多一点
        if day.isoweekday() >= 6 and rng.random() < 0.35:
            offset = min(span - 1, offset + 1)
            day = start_day + timedelta(days=offset)
        store_id = rng.randint(1, 24)
        channel_id = rng.choices([1, 2, 3, 4, 5], weights=[45, 25, 15, 10, 5])[0]
        customer_id = rng.randint(1, 800) if rng.random() < 0.72 else None
        employee_id = rng.choice(store_employees[store_id]) if channel_id == 1 else None
        campaign_id = rng.randint(1, 12) if rng.random() < 0.25 else None
        coupon_id = rng.randint(1, 20) if rng.random() < 0.15 else None
        status = rng.choices(["已完成", "已取消", "待发货"], weights=[93, 3, 4])[0]

        n_items = rng.choices([1, 2, 3, 4], weights=[40, 34, 18, 8])[0]
        gross = 0.0
        goods_net = 0.0
        cost_total = 0.0
        qty_total = 0
        picked: list[tuple[int, int, float, float]] = []
        used: set[int] = set()
        for _k in range(n_items):
            pid = rng.randint(1, 200)
            while pid in used:
                pid = rng.randint(1, 200)
            used.add(pid)
            qty = rng.choices([1, 2, 3], weights=[70, 22, 8])[0]
            prod = product_rows[pid - 1]
            list_price = float(prod[6])
            cost_price = float(prod[7])
            unit_price = round(list_price * rng.uniform(0.78, 1.0), 2)
            picked.append((pid, qty, unit_price, cost_price))
            gross += qty * list_price
            goods_net += qty * unit_price
            cost_total += qty * cost_price
            qty_total += qty

        discount = goods_net * (rng.uniform(0.03, 0.12) if campaign_id else rng.uniform(0, 0.04))
        if coupon_id:
            discount += 50 if coupon_id % 2 == 0 else goods_net * 0.05
        discount = min(discount, goods_net)
        net = goods_net - discount
        shipping = 0.0 if net >= 199 or channel_id == 1 else 10.0
        order_time = datetime.combine(day, datetime.min.time()) + timedelta(
            hours=rng.randint(9, 21), minutes=rng.randint(0, 59)
        )

        order_rows.append([
            order_id, f"SO{day.strftime('%y%m%d')}{order_id:06d}", day, order_time,
            store_id, channel_id, customer_id, employee_id, campaign_id, coupon_id,
            status, qty_total, money(gross), money(discount), money(net), money(shipping),
        ])

        remaining = net
        for idx, (pid, qty, unit_price, cost_price) in enumerate(picked):
            item_net = net * (qty * unit_price) / goods_net if goods_net else 0
            if idx == len(picked) - 1:
                item_net = remaining
            remaining -= item_net
            item_id += 1
            item_rows.append([
                item_id, order_id, pid, qty, money(float(product_rows[pid - 1][6])),
                money(unit_price), money(qty * unit_price - item_net), money(item_net),
                money(qty * cost_price), 0,
            ])

        if status != "已取消":
            payment_id += 1
            method_id = rng.choices([1, 2, 3, 4, 5], weights=[48, 30, 12, 6, 4])[0]
            payment_rows.append([
                payment_id, f"PAY{day.strftime('%y%m%d')}{payment_id:06d}", order_id,
                method_id, money(net + shipping), order_time + timedelta(minutes=rng.randint(1, 40)),
                "成功",
            ])
            if channel_id != 1 or rng.random() < 0.3:
                shipment_id += 1
                ship_day = day + timedelta(days=rng.randint(0, 2))
                if status == "待发货":
                    recv = None
                    s_status = "已发货"
                else:
                    recv = ship_day + timedelta(days=rng.randint(1, 5))
                    s_status = "已签收" if recv <= d("2026-11-30") else "运输中"
                shipment_rows.append([
                    shipment_id, f"SH{day.strftime('%y%m%d')}{shipment_id:06d}", order_id,
                    store_id % 4 + 1, ship_day, recv, rng.choice(LOGISTICS),
                    money(0 if shipping else rng.choice([0, 8, 12])),
                    s_status,
                ])

        if status == "已完成" and customer_id:
            completed_orders.append((order_id, customer_id, day, store_id, [p[0] for p in picked]))

    data["fact_sales_order"] = (["order_id", "order_no", "order_date", "order_time", "store_id",
                                 "channel_id", "customer_id", "employee_id", "campaign_id",
                                 "coupon_id", "order_status", "total_qty", "gross_amount",
                                 "discount_amount", "net_amount", "shipping_fee"], order_rows)
    data["fact_sales_order_item"] = (["item_id", "order_id", "product_id", "qty", "list_price",
                                      "unit_price", "discount_amount", "net_amount",
                                      "cost_amount", "is_gift"], item_rows)
    data["fact_payment"] = (["payment_id", "payment_no", "order_id", "method_id", "pay_amount",
                             "pay_time", "pay_status"], payment_rows)
    data["fact_shipment"] = (["shipment_id", "shipment_no", "order_id", "warehouse_id",
                              "ship_date", "receive_date", "logistics_company", "freight",
                              "status"], shipment_rows)

    # ---------------- 退货
    return_rows, return_item_rows = [], []
    sampled = rng.sample(completed_orders, 800)
    rid = 0
    ritid = 0
    for order_id_, customer_id, day, store_id, pids in sampled:
        rid += 1
        rday = min(end_day, day + timedelta(days=rng.randint(1, 12)))
        refund = round(rng.uniform(69, 899), 2)
        return_rows.append([
            rid, f"RT{rday.strftime('%y%m%d')}{rid:05d}", order_id_, rday, store_id,
            customer_id, rng.choice(RETURN_REASONS), money(refund),
            rng.choices(["已退款", "处理中", "已拒绝"], weights=[88, 9, 3])[0],
        ])
        for pid in pids[:rng.randint(1, len(pids))]:
            ritid += 1
            part = round(refund / max(1, len(pids)), 2)
            return_item_rows.append([
                ritid, rid, pid, rng.randint(1, 2), money(part),
                rng.choice(["未拆封", "已拆封", "有瑕疵"]),
            ])
    data["fact_return_order"] = (["return_id", "return_no", "order_id", "return_date",
                                  "store_id", "customer_id", "return_reason", "refund_amount",
                                  "refund_status"], return_rows)
    data["fact_return_item"] = (["return_item_id", "return_id", "product_id", "qty",
                                 "refund_amount", "item_condition"], return_item_rows)

    # ---------------- 库存快照 / 流水
    snap_rows = []
    snap_id = 0
    snap_dates = [d("2026-09-13") + timedelta(days=7 * i) for i in range(12)]
    base_stock: dict[tuple[int, int], int] = {}
    for sd in snap_dates:
        for pid in range(1, 201):
            for wh in range(1, 5):
                key = (pid, wh)
                if key not in base_stock:
                    base_stock[key] = rng.randint(30, 420)
                base_stock[key] = max(5, base_stock[key] + rng.randint(-25, 25))
                on_hand = base_stock[key]
                snap_id += 1
                snap_rows.append([
                    snap_id, sd, pid, wh, on_hand, max(0, on_hand - rng.randint(0, 10)),
                    rng.randint(0, 10), money(float(product_rows[pid - 1][7])),
                ])
    data["fact_inventory_snapshot"] = ([
        "snapshot_id", "snap_date", "product_id", "warehouse_id", "on_hand_qty",
        "available_qty", "locked_qty", "unit_cost"], snap_rows)

    move_rows = []
    move_id = 0
    move_types = [("采购入库", 1), ("销售出库", -1), ("退货入库", 1),
                  ("调拨入库", 1), ("调拨出库", -1), ("盘亏", -1)]
    for _ in range(4000):
        move_id += 1
        mday = d("2026-09-01") + timedelta(days=rng.randint(0, 89))
        mtype, sign = rng.choice(move_types)
        qty = sign * rng.randint(1, 60)
        move_rows.append([
            move_id, mday, rng.randint(1, 200), rng.randint(1, 4), mtype, qty,
            f"{['PO', 'SO', 'RT', 'TR'][rng.randint(0, 3)]}{mday.strftime('%y%m%d')}{move_id:05d}",
            f"操作员{rng.randint(1, 12):02d}",
        ])
    data["fact_inventory_movement"] = (["movement_id", "move_date", "product_id",
                                        "warehouse_id", "move_type", "qty_change", "ref_no",
                                        "operator"], move_rows)

    # ---------------- 采购 / 到货 / 调价
    po_rows, poi_rows, delivery_rows = [], [], []
    po_id = 0
    poi_id = 0
    delivery_id = 0
    for _ in range(240):
        po_id += 1
        supplier_id = rng.randint(1, 12)
        order_date = d("2026-07-01") + timedelta(days=rng.randint(0, 140))
        expected = order_date + timedelta(days=SUPPLIERS[supplier_id - 1][2])
        status = rng.choices(["已完成", "部分收货", "待收货", "已取消"],
                             weights=[62, 15, 18, 5])[0]
        total = 0.0
        n = rng.randint(2, 5)
        for _k in range(n):
            pid = rng.randint(1, 200)
            qty = rng.randint(20, 300)
            unit_cost = float(product_rows[pid - 1][7])
            amount = qty * unit_cost
            total += amount
            poi_id += 1
            poi_rows.append([poi_id, po_id, pid, qty, money(unit_cost), money(amount)])
        receive = None
        if status in ("已完成", "部分收货"):
            receive = expected + timedelta(days=rng.randint(-2, 6))
            delivery_id += 1
            dq = rng.randint(50, 600)
            delivery_rows.append([
                delivery_id, po_id, supplier_id, receive, dq,
                dq - rng.randint(0, max(1, dq // 40)),
                max(0, (receive - expected).days),
            ])
        po_rows.append([
            po_id, f"PO{order_date.strftime('%y%m%d')}{po_id:05d}", supplier_id,
            rng.randint(1, 4), order_date, expected, receive, status, money(total),
        ])
    data["fact_purchase_order"] = (["po_id", "po_no", "supplier_id", "warehouse_id",
                                    "order_date", "expected_date", "receive_date", "status",
                                    "total_amount"], po_rows)
    data["fact_purchase_order_item"] = (["po_item_id", "po_id", "product_id", "qty",
                                          "unit_cost", "amount"], poi_rows)
    data["fact_supplier_delivery"] = (["delivery_id", "po_id", "supplier_id", "delivery_date",
                                       "delivery_qty", "qualified_qty", "delay_days"],
                                      delivery_rows)

    price_rows = []
    for i in range(150):
        pid = rng.randint(1, 200)
        old = float(product_rows[pid - 1][6])
        new = round(old * rng.uniform(0.75, 1.12), 2)
        price_rows.append([
            i + 1, pid, d("2026-06-01") + timedelta(days=rng.randint(0, 180)),
            money(old), money(new),
            rng.choice(["促销", "成本上涨", "清库存", "常规调价"]), f"运营{rng.randint(1, 8)}",
        ])
    data["fact_price_change"] = (["change_id", "product_id", "change_date", "old_price",
                                  "new_price", "change_reason", "operator"], price_rows)

    # ---------------- 客流 / 活动
    visit_rows = []
    vid = 0
    for store_id in range(1, 25):
        day = start_day
        while day <= end_day:
            vid += 1
            weekend_boost = 1.45 if day.isoweekday() >= 6 else 1.0
            visitors = int(rng.gauss(220, 60) * weekend_boost)
            visitors = max(30, visitors)
            enter = int(visitors * rng.uniform(0.55, 0.8))
            deal = int(enter * rng.uniform(0.18, 0.34))
            visit_rows.append([
                vid, day, store_id, 1, visitors, enter, deal,
                money(deal * rng.uniform(180, 520)),
            ])
            day += timedelta(days=1)
    data["fact_customer_visit"] = (["visit_id", "visit_date", "store_id", "channel_id",
                                    "visitor_count", "enter_count", "deal_count",
                                    "deal_amount"], visit_rows)

    resp_rows = []
    for i in range(1500):
        cid = rng.randint(1, 12)
        campaign = campaign_rows[cid - 1]
        rday = campaign[3] + timedelta(days=rng.randint(0, 6))
        click = 1 if rng.random() < 0.38 else 0
        convert = 1 if click and rng.random() < 0.22 else 0
        resp_rows.append([
            i + 1, cid, rng.randint(1, 800), rday, campaign[6], click, convert, None,
        ])
    data["fact_campaign_response"] = (["response_id", "campaign_id", "customer_id",
                                       "response_date", "channel_id", "is_click",
                                       "is_convert", "order_id"], resp_rows)

    # ---------------- 运营 / 客服 / 人力 / 财务
    st_rows, sti_rows = [], []
    st_id = 0
    sti_id = 0
    for _ in range(60):
        st_id += 1
        sday = d("2026-06-01") + timedelta(days=rng.randint(0, 180))
        diff_total = 0
        loss = 0.0
        for _k in range(10):
            sti_id += 1
            pid = rng.randint(1, 200)
            book = rng.randint(20, 300)
            actual = book + rng.randint(-8, 6)
            diff = actual - book
            diff_total += diff
            if diff < 0:
                loss += abs(diff) * float(product_rows[pid - 1][7])
            sti_rows.append([sti_id, st_id, pid, book, actual, diff])
        st_rows.append([
            st_id, f"ST{sday.strftime('%y%m%d')}{st_id:04d}", rng.randint(1, 4), sday,
            rng.choice(["已完成", "已完成", "进行中"]), diff_total, money(loss),
        ])
    data["ops_stocktake"] = (["stocktake_id", "stocktake_no", "warehouse_id",
                              "stocktake_date", "status", "diff_qty", "loss_amount"], st_rows)
    data["ops_stocktake_item"] = (["stocktake_item_id", "stocktake_id", "product_id",
                                   "book_qty", "actual_qty", "diff_qty"], sti_rows)

    transfer_rows = []
    for i in range(100):
        frm = rng.randint(1, 4)
        to = rng.choice([w for w in range(1, 5) if w != frm])
        tday = d("2026-09-01") + timedelta(days=rng.randint(0, 90))
        transfer_rows.append([
            i + 1, f"TR{tday.strftime('%y%m%d')}{i + 1:04d}", frm, to, tday,
            rng.randint(30, 400), rng.choice(["待发出", "在途", "已入库"]),
        ])
    data["ops_transfer"] = (["transfer_id", "transfer_no", "from_warehouse_id",
                             "to_warehouse_id", "transfer_date", "total_qty", "status"],
                            transfer_rows)

    ticket_rows = []
    for i in range(900):
        created = datetime(2026, 6, 1) + timedelta(
            days=rng.randint(0, 182), hours=rng.randint(8, 22), minutes=rng.randint(0, 59))
        order_id_ = completed_orders[rng.randrange(len(completed_orders))][0] if rng.random() < 0.6 else None
        ticket_rows.append([
            i + 1, f"TK2026{i + 1:06d}", rng.randint(1, 800), order_id_, created,
            rng.choice(["物流", "质量", "退款", "咨询", "投诉"]),
            rng.choice(["低", "中", "高"]),
            rng.choices(["待处理", "处理中", "已解决", "已关闭"], weights=[6, 10, 62, 22])[0],
            round(rng.uniform(0.5, 48), 2) if rng.random() < 0.9 else None,
            rng.randint(1, 5) if rng.random() < 0.7 else None,
        ])
    data["crm_ticket"] = (["ticket_id", "ticket_no", "customer_id", "order_id", "created_at",
                           "category", "priority", "status", "handle_hours",
                           "satisfaction"], ticket_rows)

    review_rows = []
    texts = ["质量很好，物流快", "尺码偏小，建议拍大一码", "和描述一致，会回购",
             "包装有点破损", "性价比高", "颜色有色差", "客服态度不错", "用起来一般"]
    for i in range(2000):
        order_id_, customer_id, day, _store, pids = completed_orders[rng.randrange(len(completed_orders))]
        rating = rng.choices([5, 4, 3, 2, 1], weights=[52, 27, 11, 6, 4])[0]
        sentiment = "正面" if rating >= 4 else ("中性" if rating == 3 else "负面")
        review_rows.append([
            i + 1, rng.choice(pids), order_id_, customer_id, rating,
            rng.choice(texts), min(end_day, day + timedelta(days=rng.randint(0, 10))), sentiment,
        ])
    data["crm_review"] = (["review_id", "product_id", "order_id", "customer_id", "rating",
                           "content", "review_date", "sentiment"], review_rows)

    sched_rows = []
    sid = 0
    for store_id in range(1, 25):
        emps = [e[0] for e in employee_rows if e[3] == store_id]
        for day_offset in range(15):
            day = d("2026-11-16") + timedelta(days=day_offset)
            for emp in emps[:2]:
                sid += 1
                sched_rows.append([
                    sid, emp, store_id, day,
                    rng.choice(["早班", "中班", "晚班"]), rng.choice([6.0, 7.5, 8.0]),
                ])
    data["hr_schedule"] = (["schedule_id", "employee_id", "store_id", "work_date",
                            "shift", "work_hours"], sched_rows)

    expense_rows = []
    eid = 0
    for store_id in range(1, 25):
        for m in range(6, 12):
            eid += 1
            rent = round(rng.uniform(8000, 18000), 2)
            labor = round(rng.uniform(12000, 22000), 2)
            utility = round(rng.uniform(1500, 3500), 2)
            marketing = round(rng.uniform(1000, 4000), 2)
            other = round(rng.uniform(500, 2500), 2)
            expense_rows.append([
                eid, store_id, f"2026-{m:02d}", money(rent), money(labor), money(utility),
                money(marketing), money(other), money(rent + labor + utility + marketing + other),
            ])
    data["fin_store_expense"] = (["expense_id", "store_id", "stat_month", "rent_amount",
                                  "labor_amount", "utility_amount", "marketing_amount",
                                  "other_amount", "total_amount"], expense_rows)

    target_rows = []
    tid = 0
    for store_id in range(1, 25):
        for m in range(6, 12):
            tid += 1
            target_rows.append([
                tid, store_id, f"2026-{m:02d}", money(rng.uniform(65000, 105000)),
                rng.randint(800, 1600), rng.randint(60, 200),
            ])
    data["ops_store_target"] = (["target_id", "store_id", "stat_month", "target_amount",
                                 "target_orders", "target_new_customers"], target_rows)

    return data


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3306)
    parser.add_argument("--user", default="root")
    parser.add_argument("--password", default="123456Jhj////")
    parser.add_argument("--database", default=DEFAULT_DB)
    parser.add_argument("--reset", action="store_true", help="先删除同名数据库再重建")
    args = parser.parse_args()

    conn = pymysql.connect(host=args.host, port=args.port, user=args.user,
                           password=args.password, charset="utf8mb4", autocommit=True)
    with conn.cursor() as cur:
        cur.execute("SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME=%s",
                    (args.database,))
        exists = cur.fetchone()
        if exists and not args.reset:
            raise SystemExit(
                f"数据库 {args.database} 已存在。确认要重建请加 --reset（会清空该库所有数据）。"
            )
        if exists:
            cur.execute(f"DROP DATABASE `{args.database}`")
        cur.execute(
            f"CREATE DATABASE `{args.database}` DEFAULT CHARACTER SET utf8mb4 "
            f"COLLATE utf8mb4_general_ci"
        )
    conn.select_db(args.database)

    print(f"[1/3] 建表 {len(DDL)} 张 ...")
    with conn.cursor() as cur:
        for ddl in DDL:
            cur.execute(ddl)

    print("[2/3] 生成数据 ...")
    data = build_rows()
    print(f"      共 {len(data)} 张表");

    print("[3/3] 写入 ...")
    total = 0
    with conn.cursor() as cur:
        cur.execute("SET FOREIGN_KEY_CHECKS=0")
        for table, (columns, rows) in data.items():
            if not rows:
                continue
            placeholders = ",".join(["%s"] * len(columns))
            sql = (f"INSERT INTO `{table}` ({','.join('`' + c + '`' for c in columns)}) "
                   f"VALUES ({placeholders})")
            for i in range(0, len(rows), 1000):
                cur.executemany(sql, rows[i:i + 1000])
            total += len(rows)
            print(f"      {table:<28} {len(rows):>7} 行")
        cur.execute("SET FOREIGN_KEY_CHECKS=1")

    with conn.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA=%s AND TABLE_TYPE='BASE TABLE'", (args.database,)
        )
        table_count = cur.fetchone()[0]
    conn.close()
    print(f"\n完成：数据库 {args.database}，{table_count} 张表，{total} 行数据。")


if __name__ == "__main__":
    main()

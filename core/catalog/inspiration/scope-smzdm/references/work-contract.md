# 工作与运行数据契约 v2

## 请求 REQUEST.json

`schema_version: 1`，`product` 商品名，`part_number` 品牌官网零件号（例如 MFHP4CH/A），`official_url` 官网商品页（目前只接受 www.apple.com.cn），`keyword` 值得买搜索词，`must_include` 标题必须含的词，`exclude` 排除词，`max_age_days` 只看最近几天（1 至 30，默认 7），`max_posts` 最多读几篇爆料（1 至 12，默认 6）。

## 证据 EVIDENCE.json

`official` 记官网商店名、链接、零件号、`price`（官网页 `currentPrice.raw_amount` 原文）、`shown`（页面显示文字）、币种、读取时间和响应哈希。`posts` 是按时间从新到旧、通过过滤的爆料，每篇含 article_id、标题、商城、列表价文字、发帖时间、链接、值和不值票数、`post_text`（爆料页「爆料原文」段落）和 `page_status`。`skipped` 记被过滤的爆料和原因：标题不符、已过期或售罄、超出天数、超出篇数。`raw` 指向逐字保存全部响应的 RAW.json 及其 SHA-256，`request_sha256` 绑定请求文件原始字节。

## 比价结果 COMPARISON.json

每篇爆料一行：活动售价 `listed`、实付价 `paid`（都取自爆料原文）、`diff`（实付价减官网价）、`diff_pct`、`conditions`（优惠券、地区国补、会员价、百亿补贴、满减、返现红包、凑单、立减，各带原文片段）。帖子里没有实付价时 `status` 为 `no_paid_price_in_post`。`lowest_paid` 是实付价最低的一篇，`lowest_without_conditions` 是没有附加条件的实付价最低的一篇。脚本不把任何条件当作已满足，也不换算币种。

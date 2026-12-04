"""浏览器推送（第 3 波 N6）：通知的第三个离开页面的渠道 ``web_push``。

只管「怎么推」：正文白名单（``payload``）、VAPID 取钥与签名（``vapid``）、加密与一次发送
（``sender``）、订阅（``subscriptions``）、一次尝试发给几台（``fanout``）、回执与度量（``receipts``），
由 ``service.WebPush`` 收口。计数、静默、轻重、合并仍归 L11（``notifier``、``policy``），过闸、
投递记录与重试仍归 ``delivery``。
"""

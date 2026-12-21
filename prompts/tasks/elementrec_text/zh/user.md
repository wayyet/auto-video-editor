分组（items[].group_id 必须原样取自这里的 group_id）：
{{groups}}

字幕正文（按输入分组顺序）：
{{scripts}}

候选字体条目：
{{candidates}}

用户要求：
{{user_request}}

只推荐正文字幕样式；不要针对开场标题、花字或动画给建议。返回 JSON 对象，items 的组 ID 只能取自上面「分组」列表。

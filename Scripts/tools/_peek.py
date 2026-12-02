# -*- coding: utf-8 -*-
"""读新表结构 + 现有数据。"""
import json, sys
sys.path.insert(0, r'e:\HKX\工作文档\API\电子病历数据提取')
from Scripts.clients.wxwork_openapi import WeworkOpenApiClient

s = json.load(open(r'e:\HKX\工作文档\API\电子病历数据提取\config\settings.json', encoding='utf-8'))
c = WeworkOpenApiClient(corpid=s['wxwork_corpid'], corpsecret=s['wxwork_corpsecret'])

NEW_DOCID = 's3_AeIABQavAMYCN4Q6cHLW7Tai7Iha0'
SHEET_ID = 'q979lj'

# 1. 字段
print('=== 字段 ===')
try:
    fields = c.get_fields(NEW_DOCID, SHEET_ID)
    for f in fields:
        print(f'  {f.get("field_title")}  type={f.get("field_type")}  id={f.get("field_id","")}')
except Exception as e:
    print(f'get_fields 失败: {e}')

# 2. 记录
print('\n=== 现有记录 ===')
try:
    records = c.get_records(NEW_DOCID, SHEET_ID)
    print(f'共 {len(records)} 行')
    for i, r in enumerate(records):
        rid = r.get('record_id')
        vals = r.get('values') or {}
        parts = []
        for k, v in vals.items():
            txt = ''
            if isinstance(v, list) and v and isinstance(v[0], dict):
                txt = v[0].get('text', '')
            elif isinstance(v, str):
                txt = v
            parts.append(f'{k}={txt}')
        print(f'  [{i}] rid={rid}  ' + ' | '.join(parts))
except Exception as e:
    print(f'get_records 失败: {e}')

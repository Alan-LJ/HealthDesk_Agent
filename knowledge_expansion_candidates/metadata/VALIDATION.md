# 下载与完整性校验

校验日期：2026-08-12（Asia/Shanghai）

## 结果汇总

| 指标 | 结果 |
|---|---:|
| 有效 PDF | 12 |
| 有效 HTML | 6 |
| PDF 总页数 | 947 |
| 自动下载失败、待手动补充 | 3 |
| 已修改现有 RAG 索引 | 否 |

## PDF 校验

| 文件 | 页数 | 结果 |
|---|---:|---|
| `office_health_management/pdf/HSE_DSE_Workstation_Checklist_2013.pdf` | 10 | PDF 签名、解析与首页渲染通过 |
| `emotional_support/pdf/WHO_EQUIP_Foundational_Helping_Skills_2025_en.pdf` | 171 | 通过 |
| `emotional_support/pdf/WHO_Psychological_First_Aid_Guide_2011_en.pdf` | 64 | 通过 |
| `emotional_support/pdf/WHO_Psychological_First_Aid_Guide_2011_zh.pdf` | 68 | 通过 |
| `emotional_support/pdf/WHO_Doing_What_Matters_in_Times_of_Stress_2020_en.pdf` | 132 | 通过；图解型文档，建议保留页面图像信息 |
| `emotional_support/pdf/WHO_Doing_What_Matters_in_Times_of_Stress_2020_zh.pdf` | 133 | 通过；图解型文档，建议保留页面图像信息 |
| `medical_health_qa/pdf/AHRQ_Health_Literacy_Universal_Precautions_Toolkit_3rd_2024.pdf` | 214 | 通过 |
| `workplace_psychological_support/pdf/HSE_Management_Standards_Indicator_Tool_Manual.pdf` | 6 | 通过 |
| `workplace_psychological_support/pdf/WHO_ILO_Mental_Health_at_Work_Policy_Brief_2022.pdf` | 20 | 通过 |
| `office_health_management/pdf/NIOSH_Preventing_Sedentary_Work_2017.pdf` | 6 | 手动补充；PDF 签名、解析与首页渲染通过 |
| `medical_health_qa/pdf/CDC_Clear_Communication_Index_User_Guide_2019.pdf` | 36 | 手动补充；PDF 签名、解析与首页渲染通过；末尾空白页不影响正文 |
| `workplace_psychological_support/pdf/NIOSH_Worker_WellBeing_Questionnaire_2024.pdf` | 87 | 手动补充；PDF 签名、解析与首页渲染通过 |

## HTML 校验

以下页面均具有有效 HTML 结构、官方页面标题和非空正文：

- OSHA Computer Workstations — Good Working Positions
- 上海市 2026 年商务楼宇和产业园区职业健康管理试点实施方案
- NIMH Caring for Your Mental Health
- NIMH My Mental Health: Do I Need Help?
- MedlinePlus Evaluating Health Information
- WHO Burn-out: an occupational phenomenon

## 质量提示

- WHO 压力自助指南与心理急救指南同时保留中英文版本，后续去重时应按语言建立平行文档关系，不应互相判定为重复垃圾。
- 心理急救指南针对严重危机事件，只能提供支持性沟通边界、倾听和转介原则，不能直接生成日常办公心理干预。
- HSE/NIOSH 问卷和量表用于群体或组织层面的评估时，必须保留其使用说明，不宜直接把单个得分解释为医学结论。
- 生产入库前仍需进行逐章清洗、敏感场景标签、检索评测和人工抽查。

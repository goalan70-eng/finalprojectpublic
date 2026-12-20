"""Context-gated retrieval hints only. These are neither aliases nor tag decisions."""
import re

# Use the English long form to search across languages. A homograph in another
# field must not be treated as a confirmed synonym.
DOMAINS = (
    (r"물류|배송|공급망|입출고|재고|운송|logistics|supply chain|warehouse", {
        "WMS": "Warehouse Management System", "TMS": "Transportation Management System",
        "SCM": "Supply Chain Management", "EDI": "Electronic Data Interchange",
        "OMS": "Order Management System", "SKU": "Stock Keeping Unit",
        "EOQ": "Economic Order Quantity", "JIT": "Just In Time",
    }),
    (r"보안|공격|사내망|복구|인증|네트워크|security|network|recovery", {
        "VPN": "Virtual Private Network", "DDOS": "Distributed Denial of Service",
        "IDS": "Intrusion Detection System", "IPS": "Intrusion Prevention System",
        "RTO": "Recovery Time Objective", "RPO": "Recovery Point Objective",
        "MFA": "Multi Factor Authentication", "SSO": "Single Sign On",
        "IAM": "Identity and Access Management", "DLP": "Data Loss Prevention",
        "WAF": "Web Application Firewall", "ACL": "Access Control List",
    }),
    (r"고객|성과|서비스 수준|문의|영업|customer|service level|performance", {
        "CRM": "Customer Relationship Management", "SLA": "Service Level Agreement",
        "KPI": "Key Performance Indicator", "NPS": "Net Promoter Score",
        "FAQ": "Frequently Asked Questions", "CSAT": "Customer Satisfaction Score",
        "AHT": "Average Handling Time", "CAC": "Customer Acquisition Cost",
    }),
    (r"생산|제조|공장|설비|공정|산업용|manufactur|factory|production", {
        "PLC": "Programmable Logic Controller", "MES": "Manufacturing Execution System",
        "OEE": "Overall Equipment Effectiveness", "IOT": "Internet of Things",
        "BOM": "Bill of Materials", "SPC": "Statistical Process Control",
        "QC": "Quality Control", "QA": "Quality Assurance", "IIOT": "Industrial Internet of Things",
        "MTBF": "Mean Time Between Failures", "MTTR": "Mean Time To Repair",
    }),
    (r"재무|투자|회계|수익|기업|finance|investment|accounting", {
        "ROI": "Return on Investment", "ROE": "Return on Equity",
        "ROA": "Return on Assets", "EPS": "Earnings per Share",
        "ERP": "Enterprise Resource Planning", "NPV": "Net Present Value",
    }),
    (r"전력|정전|전원|전산실|데이터 센터|power supply|data center", {
        "UPS": "Uninterruptible Power Supply", "PSU": "Power Supply Unit",
        "PUE": "Power Usage Effectiveness", "ESS": "Energy Storage System",
    }),
)


def long_form(name, context):
    for pattern, terms in DOMAINS:
        if name.upper() in terms and re.search(pattern, context, re.IGNORECASE):
            return terms[name.upper()]
    return None


def resolve(matcher, targets, names, context, weak, semantic):
    """Only skip expansion for a supported local match. Keep final review mandatory."""
    hints = [(i, text) for i in weak if (text := long_form(names[i], context))]
    if not hints:
        return
    confidence = {}
    found = matcher.audit_neighbors([text for _, text in hints], targets, "", confidence=confidence)
    for j, (i, _) in enumerate(hints):
        choices = found.get(j, [])
        if not choices:
            continue
        score, margin = confidence[j]
        original = semantic[i]
        agrees = original[:1] == choices[:1]
        if margin >= 0.02 and (score >= 0.68 or (agrees and score >= 0.60)):
            semantic[i] = list(dict.fromkeys(choices[:1] + original + choices[1:]))[:6]
            weak.remove(i)

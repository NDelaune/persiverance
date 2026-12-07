"""Deterministic report and narrative helpers used by the execution engine."""
from __future__ import annotations

import json
from typing import Any


MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']


def money(value: Any, currency: str = 'USD') -> str:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        number = 0.0
    symbol = {'USD': '$', 'EUR': 'EUR ', 'GBP': 'GBP '}.get((currency or 'USD').upper(), '')
    return f'{symbol}{number:,.2f}'


def plan_for(role: str, objective: str) -> list[str]:
    lower = role.lower()
    if 'plan' in lower or 'architect' in lower:
        return [
            'Reconcile the objective with available evidence and define a measurable success condition.',
            'Baseline the source records, normalize categories and document missing data before analysis.',
            'Test the ledger for duplicates, outliers and recurring commitments that can be renegotiated.',
            'Convert each finding into an owner, expected impact, confidence score and verification method.',
            'Route the finished analysis through a quality gate before publishing recommendations.',
        ]
    if 'verif' in lower or 'quality' in lower:
        return [
            'Recompute the primary totals independently from the source rows.',
            'Check that every recommendation is supported by evidence or labelled as an assumption.',
            'Fail closed when confidence falls below the configured threshold.',
        ]
    if 'report' in lower:
        return [
            'Lead with the decision and the size of the opportunity.',
            'Show evidence, assumptions and unresolved risks separately.',
            'Give each recommendation an owner, expected impact and next action.',
        ]
    short_objective = objective[:180]
    return [
        f'Clarify the decision implied by the objective: {short_objective}',
        'Collect only the evidence needed for that decision.',
        'Produce a short finding set with explicit confidence.',
        'Recommend an action and define how success will be measured.',
    ]


def analysis_for(role: str, objective: str, data: dict[str, Any]) -> str:
    health = data.get('health_score')
    if isinstance(health, (int, float)):
        tickets = data.get('open_tickets', 'unknown')
        return f'{role} assessment: the account health score is {health} with {tickets} open ticket(s). Treat the score as a signal, not a diagnosis. Validate the root cause with the account owner, then commit to a 30-day save plan with one accountable owner and weekly leading indicators.'
    amount = data.get('amount')
    days = data.get('days_overdue')
    if isinstance(amount, (int, float)) and days is not None:
        formatted = money(amount, 'USD')
        return f'{role} assessment: {formatted} is {days} days overdue. The recommended sequence is a relationship-preserving reminder, a named-owner call, and a documented payment plan. Escalate only if the customer misses the agreed commitment.'
    total = data.get('total')
    if isinstance(total, (int, float)):
        formatted = money(total)
        records = data.get('record_count', 0)
        top = data.get('top_category', 'unknown')
        return f'{role} assessment: total spend is {formatted} across {records} records. The largest category is {top}. The evidence supports a category-level savings review, but each recommendation still needs an owner and a verification check.'
    findings = data.get('findings')
    if isinstance(findings, list) and findings:
        count = len(findings)
        return f'{role} assessment: {count} internal evidence item(s) were reviewed. The strongest next step is to convert the evidence into one testable action, then measure the result before scaling.'
    short_objective = objective[:220]
    return f'{role} is working on: {short_objective}. Evidence is limited, so the plan should state assumptions explicitly and verify them before taking irreversible action.'


def deterministic_model_summary(payload: Any) -> str:
    if isinstance(payload, dict):
        if 'total' in payload:
            total = payload.get('total')
            records = payload.get('record_count', 0)
            top = payload.get('top_category', 'unknown')
            return f'Deterministic summary: total {total} across {records} records; the largest category is {top}.'
        text = payload.get('analysis') or payload.get('summary') or payload.get('text')
        if text:
            return str(text)[:600]
    return 'Local Ollama is not available, so this node returned a deterministic summary. Start Ollama and pull a model to enable local reasoning.'


def period_label(rows: list[dict[str, Any]]) -> str:
    months = sorted({str(row.get('date', ''))[:7] for row in rows if str(row.get('date', ''))[:7]})
    labels = []
    for month in months:
        try:
            year, number = month.split('-')
            labels.append(f'{MONTHS[int(number) - 1]} {year}')
        except (ValueError, IndexError):
            labels.append(month)
    if not labels:
        return 'the current period'
    if len(labels) == 1:
        return labels[0]
    return f'{labels[0]} – {labels[-1]}'


def expense_report(data: dict[str, Any]) -> dict[str, Any]:
    currency = str(data.get('currency') or 'USD')
    total = float(data.get('total') or 0)
    savings = float(data.get('potential_savings') or 0)
    annual = float(data.get('annualized_savings') or savings * 12)
    period = str(data.get('period') or 'the current period')
    record_count = data.get('record_count', 0)
    category_count = len(data.get('by_category', [])) if isinstance(data.get('by_category'), list) else 0
    opportunities = data.get('savings_opportunities') if isinstance(data.get('savings_opportunities'), list) else []
    recommendations = []
    for opportunity in opportunities[:6]:
        if not isinstance(opportunity, dict):
            continue
        category = str(opportunity.get('category') or 'category')
        recommendations.append({
            'title': f'Reduce {category} spend',
            'detail': opportunity.get('rationale', 'Review the category against a benchmark.'),
            'monthly_savings': opportunity.get('amount', 0),
            'annualized_savings': opportunity.get('annualized', 0),
            'confidence': opportunity.get('confidence', 0.7),
            'owner': 'Finance lead',
        })
    if not recommendations:
        recommendations.append({
            'title': 'Preserve the current plan and monitor variance',
            'detail': 'The evidence did not identify a sufficiently large, well-supported savings action for this period.',
            'monthly_savings': 0,
            'annualized_savings': 0,
            'confidence': 0.7,
            'owner': 'Finance lead',
        })
    verification = data.get('verification') if isinstance(data.get('verification'), dict) else None
    verification_text = ''
    if verification:
        gate = 'passed' if verification.get('passed') else 'failed'
        gate_confidence = round(float(verification.get('confidence', 0)) * 100)
        verification_text = f' The independent verification gate {gate} at {gate_confidence}% confidence.'
    findings = data.get('findings') if isinstance(data.get('findings'), list) else []
    savings_pct = round((savings / total * 100) if total else 0, 1)
    total_text = money(total, currency)
    savings_text = money(savings, currency)
    annual_text = money(annual, currency)
    executive_summary = (
        f'Spend for {period} totaled {total_text} across {record_count} transactions and {category_count} categories. '
        f'The analysis identified {savings_text} of potential monthly savings ({savings_pct}% of spend), '
        f'equivalent to {annual_text} annualized. Findings are evidence-led; recommendations carry explicit confidence and ownership.'
        f'{verification_text}'
    )
    report = {
        'title': f'Monthly Expense Intelligence — {period}',
        'period': period,
        'currency': currency,
        'executive_summary': executive_summary,
        'findings': findings,
        'recommendations': recommendations,
        'projected_monthly_savings': round(savings, 2),
        'projected_annual_savings': round(annual, 2),
        'savings_rate': round(savings / total, 4) if total else 0,
        'metrics': {
            'total_spend': round(total, 2),
            'monthly_savings': round(savings, 2),
            'annualized_savings': round(annual, 2),
            'savings_rate': round(savings / total, 4) if total else 0,
            'transactions': record_count,
            'vendors': data.get('vendor_count', 0),
        },
        'assumptions': [
            'The supplied ledger is complete and amounts are recorded before tax where applicable.',
            'Savings rates are planning benchmarks, not negotiated commitments.',
            'One-time and annual subscriptions are treated as monthly in this prototype.',
        ],
        'next_actions': [
            'Assign an owner to the two largest opportunities within 5 business days.',
            'Validate each benchmark with a vendor quote or contract review.',
            'Re-run this workflow next month and compare verified savings against the baseline.',
        ],
        'confidence': 0.91 if record_count >= 20 else 0.82,
        'verification': verification,
    }
    markdown = report_to_markdown(report)
    return {
        'report': report,
        'markdown': markdown,
        'title': report['title'],
        'summary': executive_summary,
        'metrics': report['metrics'],
        'recommendations': recommendations,
    }


def generic_report_bundle(data: dict[str, Any], title: str) -> dict[str, Any]:
    analysis = str(data.get('analysis') or data.get('synthesis') or data.get('summary') or 'The workflow produced evidence but no narrative summary.')
    findings = data.get('findings') if isinstance(data.get('findings'), list) else []
    recommendations = data.get('recommendations') if isinstance(data.get('recommendations'), list) else [
        {'title': 'Validate before acting', 'detail': 'Confirm the highest-impact assumption with a human owner.', 'confidence': data.get('confidence', 0.7)},
    ]
    metrics = data.get('metrics') if isinstance(data.get('metrics'), dict) else {}
    report = {
        'title': title,
        'executive_summary': analysis[:1200],
        'findings': findings,
        'recommendations': recommendations,
        'metrics': metrics,
        'assumptions': ['Evidence is limited to internal records and the configured data source.'],
        'confidence': data.get('confidence', 0.72),
    }
    return {'report': report, 'markdown': report_to_markdown(report), 'title': title, 'summary': analysis[:600], 'metrics': metrics}


def report_to_markdown(report: dict[str, Any]) -> str:
    title = report.get('title') or 'Executive report'
    lines = [f'# {title}', '']
    summary = report.get('executive_summary')
    if summary:
        lines.extend(['## Executive summary', '', str(summary), ''])
    findings = report.get('findings')
    if isinstance(findings, list) and findings:
        lines.extend(['## Findings', ''])
        for finding in findings[:12]:
            if isinstance(finding, dict):
                label = finding.get('title') or 'Finding'
                detail = finding.get('detail') or finding.get('evidence') or ''
                lines.append(f'- **{label}** — {detail}')
            else:
                lines.append(f'- {finding}')
        lines.append('')
    recommendations = report.get('recommendations')
    if isinstance(recommendations, list) and recommendations:
        lines.extend(['## Recommendations', '', '| Action | Rationale | Monthly impact | Confidence | Owner |', '| --- | --- | ---: | ---: | --- |'])
        for item in recommendations[:10]:
            if not isinstance(item, dict):
                continue
            label = item.get('title') or 'Action'
            detail = str(item.get('detail') or item.get('rationale') or '').replace('|', '/')
            impact = item.get('monthly_savings', item.get('annualized_savings', ''))
            if isinstance(impact, (int, float)):
                impact_text = money(impact, str(report.get('currency') or 'USD'))
            else:
                impact_text = str(impact or '')
            confidence = item.get('confidence')
            confidence_text = f'{round(float(confidence) * 100)}%' if isinstance(confidence, (int, float)) else ''
            owner = item.get('owner') or ''
            lines.append(f'| {label} | {detail[:220]} | {impact_text} | {confidence_text} | {owner} |')
        lines.append('')
    metrics = report.get('metrics')
    if isinstance(metrics, dict) and metrics:
        lines.extend(['## Key metrics', ''])
        for key, value in list(metrics.items())[:10]:
            label = str(key).replace('_', ' ').title()
            lines.append(f'- **{label}:** {value}')
        lines.append('')
    assumptions = report.get('assumptions')
    if isinstance(assumptions, list) and assumptions:
        lines.extend(['## Assumptions', ''])
        lines.extend(f'- {item}' for item in assumptions[:8])
        lines.append('')
    next_actions = report.get('next_actions')
    if isinstance(next_actions, list) and next_actions:
        lines.extend(['## Next actions', ''])
        lines.extend(f'- {item}' for item in next_actions[:8])
        lines.append('')
    verification = report.get('verification')
    if isinstance(verification, dict):
        status = 'PASSED' if verification.get('passed') else 'FAILED'
        confidence = round(float(verification.get('confidence', 0)) * 100)
        lines.extend(['## Verification', '', f'Quality gate: **{status}** at {confidence}% confidence.', ''])
    commentary = report.get('agent_commentary')
    if commentary:
        model = report.get('agent_model')
        lines.extend(['## Agent commentary', ''])
        if model:
            lines.extend([f'> Written by `{model}` from the deterministic evidence above. Metrics and recommendations are not model-derived.', ''])
        lines.extend([str(commentary), ''])
    return '\n'.join(lines).strip() + '\n'

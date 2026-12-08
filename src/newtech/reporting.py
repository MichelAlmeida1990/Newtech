import datetime as dt
from zoneinfo import ZoneInfo

SAO_PAULO = ZoneInfo('America/Sao_Paulo')


def _parse_utc_timestamp(value, label):
    try:
        parsed = dt.datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f'{label} inválido: use o formato AAAA-MM-DD HH:MM:SS.') from exc
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(dt.UTC).replace(tzinfo=None)
    return parsed.strftime('%Y-%m-%d %H:%M:%S')


def operational_date(timestamp):
    try:
        value = dt.datetime.fromisoformat(timestamp)
    except (TypeError, ValueError) as exc:
        raise ValueError('Data de movimentação inválida: use o formato AAAA-MM-DD HH:MM:SS.') from exc
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(SAO_PAULO).date()


def approved_series(db, today, days, user_id=None):
    first = today - dt.timedelta(days=days - 1)
    daily = dict(db.execute('''
        SELECT e.day, SUM(e.cents)
        FROM expenses e
        LEFT JOIN expense_reversals er ON er.expense_id=e.id
        WHERE e.status='Aprovada' AND er.expense_id IS NULL AND e.day BETWEEN ? AND ?
          AND (? IS NULL OR e.user_id=?)
        GROUP BY e.day
    ''', (first.isoformat(), today.isoformat(), user_id, user_id)))
    step = 1 if days == 7 else 7
    result = []
    for offset in range(0, days, step):
        start = first + dt.timedelta(days=offset)
        end = start + dt.timedelta(days=step - 1)
        total = sum(daily.get((start + dt.timedelta(days=index)).isoformat(), 0) for index in range(step))
        result.append((start, end, total))
    return result


def closing_period(start, end):
    if not start or not end:
        raise ValueError('Informe as datas de início e fim.')
    try:
        first, last = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    except ValueError as exc:
        raise ValueError('Informe datas válidas para o período.') from exc
    if not dt.date(2000, 1, 1) <= first <= last < dt.date(9999, 12, 31):
        raise ValueError('Informe um período com início anterior ou igual ao fim.')
    if (last - first).days >= 366:
        raise ValueError('Selecione um período de até 366 dias.')
    bounds = [dt.datetime.combine(day, dt.time.min, SAO_PAULO).astimezone(dt.timezone.utc)
              for day in (first, last + dt.timedelta(days=1))]
    return first, last, *(value.strftime('%Y-%m-%d %H:%M:%S') for value in bounds)


def closing_rows(db, start_utc, end_utc):
    start_utc = _parse_utc_timestamp(start_utc, 'Início do período')
    end_utc = _parse_utc_timestamp(end_utc, 'Fim do período')
    if start_utc > end_utc:
        raise ValueError('O início do período deve ser anterior ou igual ao fim.')
    return db.execute('''
        WITH totals AS (
            SELECT l.user_id,
                SUM(CASE WHEN created_at < :start THEN cents ELSE 0 END) AS opening,
                SUM(CASE WHEN created_at >= :start AND cents > 0 AND er.expense_id IS NULL THEN cents ELSE 0 END) AS credited,
                SUM(CASE WHEN created_at >= :start AND l.expense IS NOT NULL THEN -cents ELSE 0 END) AS approved,
                SUM(CASE WHEN created_at >= :start AND ((cents < 0 AND l.expense IS NULL)
                    OR er.expense_id IS NOT NULL) THEN cents ELSE 0 END) AS adjustments
            FROM ledger l LEFT JOIN expense_reversals er ON er.adjustment_id=l.id
            WHERE created_at < :end GROUP BY l.user_id
        )
        SELECT users.id, users.name, COALESCE(opening, 0) AS opening,
            COALESCE(credited, 0) AS credited, COALESCE(approved, 0) AS approved,
            COALESCE(adjustments, 0) AS adjustments,
            COALESCE(opening + credited - approved + adjustments, 0) AS closing
        FROM users LEFT JOIN totals ON totals.user_id=users.id
        WHERE users.admin=0 ORDER BY users.name, users.id
    ''', {'start': start_utc, 'end': end_utc}).fetchall()

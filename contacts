import re

def clean(value):
    if not isinstance(value,str):return None
    nick=re.sub(r'^(?:https?://)?(?:t\.me/|@)','',str(value).strip(),flags=re.I).rstrip('/')
    return nick if re.fullmatch('[a-zA-Z][a-zA-Z0-9_]{3,31}',nick) else None

def public_names(raw):
    out={}
    for account,entry in raw['accounts'].items():
        profile=entry.get('profile') or {}
        for tag in ('Telegram','ContactTG'):
            values=profile.get(tag) or []
            if isinstance(values,list) and values and clean(values[0]):
                out[account]=clean(values[0])
                break
    return out

def linked(registry,account):
    # Only MonteNet's private Telegram handler records the montenet touch.
    # An imported Stellar binding and a group message are not evidence of a DM.
    row=registry.execute('''SELECT c.username,
        c.last_source='montenet' OR EXISTS(
            SELECT 1 FROM contact_log l WHERE l.tg_id=b.tg_id AND l.source='montenet')
        FROM bindings b LEFT JOIN contacts c ON c.tg_id=b.tg_id
        WHERE b.account=?''',(account,)).fetchone()
    if not row:return None
    return dict(nick=clean(row[0]),dialog=True if row[1] else None)

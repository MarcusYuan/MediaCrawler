"""Extract public creator routing identifiers locally; never resolve share URLs online."""
import re
from urllib.parse import parse_qs, unquote, urlsplit


def extract_author_identity(aweme):
    author = aweme.get('author') or {}
    author = author if isinstance(author, dict) else {}

    def identifier(value):
        if isinstance(value, (str, int)) and re.fullmatch(r'[A-Za-z0-9_-]+', str(value)):
            return str(value)
        return ''

    sec_uid = identifier(author.get('sec_uid') or author.get('sec_user_id'))
    uid = identifier(author.get('uid') or author.get('user_id') or aweme.get('author_uid'))
    # Only inspect author/share metadata, not arbitrary video/music identifiers.
    def inspect(value):
        nonlocal sec_uid, uid
        if isinstance(value, dict):
            sec_uid = sec_uid or identifier(value.get('sec_uid') or value.get('sec_user_id'))
            for child in value.values():
                inspect(child)
        elif isinstance(value, str) and ('douyin.com' in value):
            url = urlsplit(unquote(value))
            if not (url.hostname == 'douyin.com' or (url.hostname or '').endswith('.douyin.com')):
                return
            query = parse_qs(url.query)
            sec_uid = sec_uid or identifier((query.get('sec_uid') or query.get('sec_user_id') or [''])[0])
            match = re.search(r'/(?:user|share/user)/([^/?]+)', url.path)
            if match:
                candidate = identifier(match.group(1))
                if candidate.isdigit():
                    uid = uid or candidate
                else:
                    sec_uid = sec_uid or candidate
    for metadata in (author, aweme.get('share_info'), aweme.get('share_url'), aweme.get('author_sec_uid')):
        inspect(metadata)
    sec_uid = sec_uid or identifier(aweme.get('author_sec_uid'))
    return {'sec_uid': sec_uid, 'uid': uid,
            'creator_url': f'https://www.douyin.com/user/{sec_uid}' if sec_uid else '',
            'creator_id': sec_uid or uid}

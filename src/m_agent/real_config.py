"""Local, explicit credentials for the real demo; never serialized to its UI."""
from dataclasses import dataclass, field
from pathlib import Path
import math
import os
import re
from urllib.parse import urlsplit


def read_env(path):
    """Read literal assignments only: no interpolation, escapes or shell evaluation."""
    values = {}
    with Path(path).open('r', encoding='utf-8-sig') as stream:
        text = stream.read(1024 * 1024 + 1)
    if len(text) > 1024 * 1024:
        raise ValueError('Configuration exceeds the one MiB limit')
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.removeprefix('export ').split('=', 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in '\"\'':
            value = value[1:-1]
        key = key.strip()
        if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key):
            values[key] = value
    return values


@dataclass(frozen=True)
class Endpoint:
    base_url: str
    model: str
    api_key: str = field(repr=False)
    timeout: float = 90.0

    def __post_init__(self):
        try:
            if not isinstance(self.base_url, str) or any(ord(ch) <= 32 for ch in self.base_url):
                raise ValueError()
            url = urlsplit(self.base_url)
            port = url.port
            if (url.scheme != 'https' or not url.hostname or url.username is not None
                    or url.password is not None or url.query or url.fragment
                    or (port is not None and not 1 <= port <= 65535)):
                raise ValueError()
        except (TypeError, ValueError):
            raise ValueError('API endpoint must be an HTTPS URL without credentials, query or fragment') from None
        if (not isinstance(self.api_key, str) or not self.api_key
                or not isinstance(self.model, str) or not self.model.strip()):
            raise ValueError('API key and model must be configured')
        if (len(self.api_key) > 4096 or any(ord(ch) <= 32 or ord(ch) > 126 for ch in self.api_key)
                or len(self.model) > 128 or any(ord(ch) < 32 for ch in self.model)):
            raise ValueError('API key or model contains invalid characters or exceeds its limit')
        if (type(self.timeout) not in (int, float) or not math.isfinite(self.timeout)
                or not 0 < self.timeout <= 600):
            raise ValueError('API timeout must be a finite number in (0, 600] seconds')


@dataclass(frozen=True)
class RealConfig:
    llm: Endpoint
    embedding: Endpoint
    embedding_dimensions: int = 1024

    def __post_init__(self):
        if (type(self.embedding_dimensions) is not int
                or not 1 <= self.embedding_dimensions <= 4096):
            raise ValueError('Embedding dimensions must be an integer in 1..4096')

    @classmethod
    def load(cls, path='.env'):
        values = read_env(path) if Path(path).is_file() else {}
        values.update({k: v for k, v in os.environ.items() if k.startswith('M_AGENT_')})
        def endpoint(prefix):
            try:
                timeout = float(values.get(prefix + '_TIMEOUT', '90'))
            except (ValueError, TypeError):
                raise ValueError('API timeout must be numeric') from None
            return Endpoint(values.get(prefix + '_BASE_URL', ''), values.get(prefix + '_MODEL', ''),
                            values.get(prefix + '_API_KEY', ''), timeout)
        try:
            dimensions = int(values.get('M_AGENT_EMBED_DIMENSIONS', '1024'))
        except (ValueError, TypeError):
            raise ValueError('Embedding dimensions must be an integer') from None
        return cls(endpoint('M_AGENT_LLM'), endpoint('M_AGENT_EMBED'),
                   dimensions)

    def public(self):
        return {'llm': {'model': self.llm.model, 'base_url': self.llm.base_url},
                'embedding': {'model': self.embedding.model, 'base_url': self.embedding.base_url,
                              'dimensions': self.embedding_dimensions}, 'mode': 'real'}

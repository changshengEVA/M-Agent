"""Make two small authenticated real API probes; never write credentials."""
import asyncio
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from m_agent.real_config import RealConfig
from m_agent.adapters.http_models import ChatClient, EmbeddingClient


async def probe(output='artifacts/real-validation/api-probe.json'):
    config = RealConfig.load()
    llm = ChatClient(config.llm)
    embedding = EmbeddingClient(config.embedding, dimensions=config.embedding_dimensions)

    async def chat():
        try:
            models = await llm.request('models', None)
            reply = await llm.chat([{'role': 'system', 'content': 'Return JSON only.'},
                                   {'role': 'user', 'content': 'Return {"ready":true}.'}])
            return {'passed': json.loads(reply).get('ready') is True,
                    'available_models': [m['id'] for m in models.get('data', [])], 'events': list(llm.events)}
        except Exception as exc:
            return {'passed': False, 'error': str(exc), 'events': list(llm.events)}

    async def embed():
        try:
            vectors = await embedding.embed(['发布会需要无障碍通道。', '活动场地要方便轮椅通行。'])
            return {'passed': len(vectors) == 2, 'dimensions': [len(v) for v in vectors],
                    'events': list(embedding.events)}
        except Exception as exc:
            return {'passed': False, 'error': str(exc), 'events': list(embedding.events)}

    a, b = await asyncio.gather(chat(), embed())
    result = {'configuration': config.public(), 'llm': a, 'embedding': b}
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False))
    return a['passed'] and b['passed']


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    sys.exit(0 if asyncio.run(probe()) else 1)

from .base import ProviderAdapter, ProviderError, ProviderTimeout
from .legacy import APIMartAdapter, FlaskEndpointAdapter, OpenAITaskAdapter
from .openai_compatible import OpenAICompatibleImageAdapter
from .hotgen import HotgenAdapter
from .kavilo import KaviloAdapter
from .lovart import LovartAdapter
from .oiioii import OiiOiiAdapter
from .sousaku import SousakuAdapter
from .weavy import WeavyAdapter
from .wavespeed import WaveSpeedAdapter

__all__ = [
    "APIMartAdapter",
    "FlaskEndpointAdapter",
    "HotgenAdapter",
    "KaviloAdapter",
    "LovartAdapter",
    "OiiOiiAdapter",
    "OpenAITaskAdapter",
    "OpenAICompatibleImageAdapter",
    "ProviderAdapter",
    "ProviderError",
    "ProviderTimeout",
    "SousakuAdapter",
    "WeavyAdapter",
    "WaveSpeedAdapter",
]

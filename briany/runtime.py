# SPDX-License-Identifier: Apache-2.0
"""Builds the Telegram handler from environment variables. Used by the web app (app.py); nothing here prints a secret."""
from __future__ import annotations

from briany.config import ConfigError, Settings
from briany.logging_setup import setup_logging


def _core(env=None, client=None):
    """Settings -> Redis -> instrument list -> Bot. Shared by the Telegram handler and the web chat."""
    from briany.bot import Bot
    from briany.evidence import Assembler
    from briany.indexfile import IndexClient
    from briany.llm import Chain, GeminiClient, GroqClient
    from briany.news import NewsClient
    from briany.nse import NseClient, RedisCache
    from briany.store import RedisStore
    from briany.symbols import Resolver
    from briany.telegram_bot import State

    settings = Settings.from_env(env).validate()
    setup_logging(settings.log_level, settings.secret_values())
    if client is None:
        from briany.ingest import redis_url_problem, redis_url_structure_problem
        problem = redis_url_problem(settings.redis_url) or redis_url_structure_problem(settings.redis_url)
        if problem:
            raise ConfigError(problem)                                   # the message never contains the value
        import redis
        client = redis.Redis.from_url(settings.redis_url, decode_responses=True,
                                      socket_timeout=10, socket_connect_timeout=5)
    store = RedisStore(client)
    _day, instruments = store.get_instruments()
    if not instruments:
        raise ConfigError("no instrument list stored in Redis; run ingest-prices with refresh_instruments = yes")
    resolver = Resolver(instruments)
    _names_day, names = store.get_names()                           # full company names; empty until refresh-names has run
    providers = [GroqClient(settings.groq_api_key, model=settings.groq_model)]
    if settings.gemini_api_key:
        providers.append(GeminiClient(settings.gemini_api_key, model=settings.gemini_model))
    cache = RedisCache(client)
    assembler = Assembler(store, NseClient(cache=cache, min_interval=settings.nse_min_interval_seconds),
                          NewsClient(cache=cache), resolver, names=names, index=IndexClient(cache=cache))
    from briany.us_evidence import UsAssembler
    bot = Bot(assembler, Chain(providers), resolver, us=UsAssembler(store))
    state = State(client, context_ttl=settings.context_ttl_seconds, per_minute=settings.rate_limit_per_minute,
                  per_day=settings.rate_limit_per_day)
    return settings, bot, state


def build_handler(env=None, client=None, api_post=None):
    """Settings -> Redis -> instrument list -> Bot -> Handler. `client` and `api_post` exist so tests can inject fakes."""
    from briany.telegram_bot import Handler, TelegramApi, default_post
    settings, bot, state = _core(env, client)
    api = TelegramApi(settings.telegram_bot_token, post=api_post or default_post)
    return Handler(bot, api, state, settings.allowed_telegram_ids)


def build_webchat(env=None, client=None):
    """The same Bot and limits behind the Order Flow chat panel. One fixed user, so one shared set of limits."""
    from briany.webchat import WebChat
    _settings, bot, state = _core(env, client)
    return WebChat(bot, state)

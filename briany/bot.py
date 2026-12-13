# SPDX-License-Identifier: Apache-2.0
"""The whole path from a question to a message: route -> assemble -> write (or fall back) -> validate -> footer.

The model only routes and, for price-move packets, rephrases. Returns, filings lists, refusals,
clarifications and every unsupported question are answered by code. English only.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from datetime import datetime
from html import escape as _escape

from briany.answer import (SUMMARY_SYSTEM, build_footer, compose_move, fallback_text, premise_note,
                           summary_input, validate_summary, validate_text)
from briany.evidence import IST, Packet
from briany.llm import LlmError
from briany.router import Context, Route, Routed, find_companies, find_indices, route_question
from briany.us_answer import render_us, us_footer, us_premise_note
from briany.us_router import US_TOOLS, us_route

WRITER_KINDS = ("move",)          # packet kinds whose wording the model may rephrase (all others are code-built)

HELP = ("I answer questions about one stock or ETF at a time (NSE-listed, plus a few US names):\n"
        "- Why it moved: 'why is Tata Steel up today?'\n"
        "- Price return: 'TCS 6 month return' (1 week, 1 month, 3 months, 6 months, 1 year or year to date)\n"
        "- Filings and dates: 'any announcements from Infosys?'\n"
        "- Index: 'Nifty 50 close today', 'Bank Nifty on 3 Nov' or 'Nifty IT 3 month return' (NSE indices)\n"
        "- Flows and deals: 'FII DII today', 'FII flows last month', 'bulk deals in TCS', 'block deals today'\n"
        "- Compare two: 'compare TCS and Infosys over 1 year' (stocks or indices, one period)\n"
        "- US markets, in dollars: 'why did NVDA fall?', 'Apple 1 month return', 'compare AAPL and MSFT over 1 year', 'S&P 500 close', "
        "'Microsoft filings' (SPY, QQQ, DIA, IWM, Apple, Microsoft, Nvidia, JPMorgan, Coca-Cola and the S&P 500, Nasdaq, Dow and VIX)\n"
        "Prices are end-of-day closes, not live quotes. Information only, not investment advice.")
UNSUPPORTED = {
    "comparison": "I can compare two stocks, ETFs or NSE indices over a period, for example 'compare TCS and Infosys over "
                  "1 year'. I can't compare more than two, or compare other things such as a single day's moves.",
    "compare_period": "Tell me the period to compare over: 1 week, 1 month, 3 months, 6 months, 1 year or year-to-date. "
                      "For example: 'compare TCS and Infosys over 1 year'.",
    "advice": "I don't give buy, sell or hold advice. I can show what happened to a stock and what was announced, "
              "for example 'why is Reliance up today?'.",
    "prediction": "I can't predict prices. I can show what happened to a stock and what was announced.",
    "market_data": "I can't give that market-wide figure. I do have the daily FII/DII flows and bulk, block and "
                   "short-selling deals ('FII DII today', 'bulk deals today') and NSE index closes ('Nifty 50 close today').",
    "flows_stock": "FII/DII figures are market-wide daily totals; I can't show what FIIs or DIIs did in one stock. "
                   "Try 'FII DII today'.",
    "index_not_covered": "I have NSE indices (for example Nifty 50, Nifty Bank, Nifty IT, India VIX) and the US S&P 500, "
                         "Nasdaq, Dow and VIX. Other indices, such as the BSE Sensex, are not covered.",
    "period": "I can give 1 week, 1 month, 3 months, 6 months, 1 year or year-to-date returns.",
    "company_not_found": "I couldn't tell which company you mean. Please give the company name or NSE symbol.",
    "mixed_markets": "I can answer about US instruments or about NSE ones, but not both in one question: the prices are in different \
currencies and the markets keep different calendars. Ask about each on its own.",
    "us_dividends": "I don't have dividend or ex-dividend dates for US instruments, and the US prices I show are not adjusted for \
dividends. I can show a day's move, a price return, a comparison, an index close or the latest SEC filings.",
    "other": "I can answer questions about one NSE-listed stock, or one of a few US stocks and ETFs: why it moved, its return "
             "over a period, or its latest filings and results dates. For an NSE or US index I can give its close on a day.",
}
# market_data, when the question names a stock: not a market-wide figure, so say what can be asked about a stock
STOCK_PRICE = ("I don't have a latest price or close for a single stock. I can show why a stock moved "
               "('why is TCS up today?'), its return over a period ('TCS 1 month return') and its latest filings "
               "('TCS results date'). For an NSE index I can give its close ('Nifty 50 close today').")
ERROR_TEXT = "Something went wrong while preparing that answer. Please try again in a moment."
NOT_THAT = "No problem. Send the company's full name or its NSE symbol."

# A clarification ("Did you mean X? Reply yes, or send the NSE symbol.") keeps its question in the Context, so a bare
# 'yes', or a symbol, answers it. Only tools about one named company can wait; a comparison cannot.
PENDING_TOOLS = ("why_moved", "period_return", "events", "index_close", "large_deals")
YES = re.compile(r"(y|yes|yeah|yep|yup|ok|okay|correct|right|sure)[.! ]*", re.I)
NO = re.compile(r"(n|no|nope|nah)[.! ]*", re.I)
SYMBOL_AT_END = re.compile(r"\(([^()]+)\)\s*$")
MAX_REPLY_SYMBOL = 20


SUMMARY_MAX_TOKENS = 2000        # output budget for the opening summary; reasoning models spend part of it thinking


@dataclass(frozen=True)
class Answer:
    text: str                       # final message, including the footer
    kind: str                       # move | return | events | clarify | fixed | error
    route: Route | None
    packet: Packet | None
    writer: str                     # llm:<provider> | fallback (model text unavailable or rejected) | code | fixed | error
    problems: tuple                 # validator problems from rejected model text (for logs)
    context: Context
    routed: Routed | None = None
    write_attempts: tuple = ()      # ((provider, outcome), ...) for the model-written summary
    body: str | None = None         # message without the footer (None = the whole text is the body)
    footer_html: str = ""           # footer with Telegram HTML links

    @property
    def telegram_html(self) -> str:
        """Body escaped for Telegram HTML, then the HTML footer (its links and text are built escaped)."""
        body = _escape(self.text if self.body is None else self.body, quote=False)
        return body + ("\n\n" + self.footer_html if self.footer_html else "")


class Bot:
    def __init__(self, assembler, chain, resolver, now=None, us=None):
        self.asm, self.chain, self.resolver, self.us = assembler, chain, resolver, us     # us: a UsAssembler; None keeps the bot NSE-only
        self._now = now or (lambda: datetime.now(IST))

    def _us_packet(self, route: Route) -> Packet:
        a, us = route.args, self.us
        if route.tool == "us_move":
            return us.move(a["symbol"], on=a.get("date"))
        if route.tool == "us_index":
            return us.index_level(a["symbol"], on=a.get("date"))
        if route.tool == "us_return":
            return us.period_return(a["symbol"], label=a["period"])
        if route.tool == "us_compare":
            return us.compare_returns(a["symbols"], label=a["period"])
        return us.filings(a["symbol"])

    def _us_answer(self, question: str, route: Route, routed: Routed, context: Context) -> Answer:
        """A US answer is built by code from the packet (no model writes any of it); the company becomes the follow-up context."""
        packet = self._us_packet(route)
        text = render_us(packet)
        notes = us_premise_note(question, packet)
        if notes:
            first, _, rest = text.partition("\n")
            text = "\n".join([first, *notes] + ([rest] if rest else []))
        refreshed = (self.us.store.get_us_meta("alpaca") or {}).get("asof", "")
        footer, footer_html = us_footer(packet, refreshed), us_footer(packet, refreshed, html_links=True)
        ctx = (Context(packet.symbol, packet.name, market="us")
               if packet.status == "ok" and packet.kind != "us_compare" else context)
        return Answer(text + "\n\n" + footer, packet.kind, route, packet, "code", (), ctx, routed, (), body=text, footer_html=footer_html)

    def _packet(self, route: Route) -> Packet:
        a = route.args
        if route.tool == "why_moved":
            return self.asm.why_moved(a["query"], on=a.get("date"))
        if route.tool == "index_close":
            return self.asm.index_close(a["query"], on=a.get("date"))
        if route.tool == "fii_dii":
            return self.asm.fii_dii(on=a.get("date"), label=a.get("period"))
        if route.tool == "large_deals":
            return self.asm.large_deals(query=a.get("query"), kind=a.get("kind"), on=a.get("date"))
        if route.tool == "compare_returns":
            return self.asm.compare_returns(a["queries"], label=a["period"])
        if route.tool == "period_return":
            return self.asm.period_return(a["query"], label=a["period"])
        return self.asm.events(a["query"])

    def _compose(self, packet: Packet, question: str = ""):
        notes, shown = premise_note(question, packet), []
        if packet.status != "ok" or packet.kind not in WRITER_KINDS:
            return fallback_text(packet, notes, shown), "code", [], (), shown   # code by design; no model involved
        problems = []

        def validate(text):
            found = validate_summary(text, packet)
            if found:
                problems.extend(found)
                raise ValueError("; ".join(found))
        attempts = ()
        try:
            summary, provider, attempts = self.chain.write(SUMMARY_SYSTEM, summary_input(packet), max_tokens=SUMMARY_MAX_TOKENS,
                                                            validate=validate)
            body = compose_move(packet, summary, notes, shown)
            final = validate_text(body, packet)                    # a last check on the assembled message
            if not final:
                return body, f"llm:{provider}", problems, tuple(attempts), shown
            problems.extend("assembled message: " + x for x in final)
        except LlmError as e:
            attempts = getattr(e, "attempts", ())
        shown = []
        return fallback_text(packet, notes, shown), "fallback", problems, tuple(attempts), shown

    @staticmethod
    def _pending_of(context: Context):
        """The waiting question as a dict, or None (nothing waiting, or the stored text is not what this code wrote)."""
        try:
            p = json.loads(context.pending) if context.pending else None
            ok = (isinstance(p, dict) and p.get("tool") in PENDING_TOOLS and isinstance(p.get("args"), dict)
                  and isinstance(p.get("q"), str) and isinstance(p.get("choices"), list) and p["choices"]
                  and all(isinstance(c, list) and len(c) == 2 and all(isinstance(x, str) for x in c) for c in p["choices"]))
            return p if ok else None
        except ValueError:
            return None

    def _pending_reply(self, text: str, pending: dict, context: Context):
        """A message sent while a clarification waits. Returns an Answer to send, or (route, the original question) when the
        message confirms a company, or None when it is something else (then it is routed as a new question)."""
        t = " ".join(str(text or "").split())
        choices = pending["choices"]
        if NO.fullmatch(t):
            return Answer(NOT_THAT, "fixed", None, None, "fixed", (), replace(context, pending=""))
        symbol = ""
        if YES.fullmatch(t):
            if len(choices) != 1:                       # 'yes' to a list of options does not say which
                opts = "; ".join(f"{name} ({sym})" for sym, name in choices)
                return Answer(f"Which one do you mean: {opts}? Reply with the symbol.", "fixed", None, None, "fixed", (), context)
            symbol = choices[0][0]
        elif t and " " not in t and len(t) <= MAX_REPLY_SYMBOL:
            res = self.resolver.resolve(t)             # a single word that names one company is that company
            if res.status in ("exact", "confident"):
                symbol = res.best.symbol
        if not symbol:
            return None
        return Route(pending["tool"], {**pending["args"], "query": symbol}, "confirm"), pending["q"]

    @staticmethod
    def _with_pending(context: Context, route: Route, question: str, packet: Packet) -> Context:
        """The context after a clarification: the same company as before, plus the question and the options it offered."""
        choices = []
        for c in packet.choices:
            m = SYMBOL_AT_END.search(c)
            if m:
                choices.append([m.group(1), c[:m.start()].strip()])
        if route.tool not in PENDING_TOOLS or not route.args.get("query") or not choices:
            return replace(context, pending="")
        return replace(context, pending=json.dumps({"tool": route.tool, "args": route.args, "q": question, "choices": choices},
                                                   separators=(",", ":"), ensure_ascii=False))

    def ask(self, question: str, context: Context | None = None) -> Answer:
        context = context or Context()
        today = self._now().astimezone(IST).date().isoformat()
        try:
            pending = self._pending_of(context)
            reply = self._pending_reply(question, pending, context) if pending else None
            if isinstance(reply, Answer):
                return reply
            if reply:
                route, question = reply                # 'yes' or a symbol: the waiting question, now with its company
                routed = Routed(route)
            else:
                us_found = us_route(question, self.resolver, today, context) if self.us is not None else None
                routed = Routed(us_found) if us_found else route_question(question, self.chain, self.resolver, today, context)
                route = routed.route
            context = replace(context, pending="")     # whatever happens next, the old question no longer waits
            if route.tool == "smalltalk":
                return Answer(HELP, "fixed", route, None, "fixed", (), context, routed)
            if route.tool == "unsupported":
                reason = route.args.get("reason")
                text = UNSUPPORTED.get(reason, UNSUPPORTED["other"])
                if reason == "market_data" and not find_indices(question) and find_companies(question, self.resolver):
                    text = STOCK_PRICE                 # a named stock, not a market-wide figure: say what can be asked about it
                return Answer(text, "fixed", route, None, "fixed", (), context, routed)
            if route.tool in US_TOOLS:
                return self._us_answer(question, route, routed, context)
            packet = self._packet(route)
            text, writer, problems, w_attempts, shown = self._compose(packet, question)
            footer = "" if packet.status == "clarify" else build_footer(packet, factors=shown)
            footer_html = "" if packet.status == "clarify" else build_footer(packet, factors=shown, html_links=True)
            if packet.status == "clarify":
                new_ctx = self._with_pending(context, route, question, packet)
            else:
                new_ctx = Context(packet.symbol, packet.name) if packet.symbol else context
            return Answer(text + ("\n\n" + footer if footer else ""), packet.kind, route, packet, writer,
                          tuple(problems), new_ctx, routed, w_attempts, body=text, footer_html=footer_html)
        except Exception as e:  # noqa: BLE001 - the bot must always answer; log the type only (no secrets)
            return Answer(ERROR_TEXT, "error", None, None, "error", (type(e).__name__,), context)

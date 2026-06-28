"""Provedor de texto local via Ollama (``/api/chat``).

Espelha o contrato de :class:`GeminiLLMProvider`, mas conversa com um servidor
Ollama rodando na máquina (``ollama serve``). Assim a mesma aplicação roda
100% offline trocando apenas ``LLM_PROVIDER=ollama`` no ``.env``.

O cliente ``httpx.AsyncClient`` é barato e offline, então é criado de forma
preguiçosa na primeira chamada — nenhuma conexão é aberta no construtor.
"""

from __future__ import annotations

from typing import Any, Sequence

from loguru import logger

from .base import (
    LLMProvider,
    LLMResponse,
    Message,
    ProviderError,
    Role,
    Tool,
    ToolCall,
)


class OllamaLLMProvider(LLMProvider):
    """Geração de texto e *function-calling* contra um Ollama local."""

    name = "ollama"

    def __init__(
        self,
        *,
        host: str,
        model: str,
        timeout_s: float = 120.0,
        think: bool = False,
    ) -> None:
        super().__init__(model)
        self.host = host.rstrip("/")
        self.timeout_s = timeout_s
        # Modelos de raciocínio (Gemma 3n, qwen3, deepseek-r1…) gastam o orçamento
        # de tokens "pensando" e devolvem `content` vazio. Para as tarefas de
        # geração do SINAPSE queremos a RESPOSTA, não o traço de raciocínio —
        # então desligamos o "thinking" por padrão (`think=False`). É um no-op
        # seguro em modelos que não raciocinam.
        self.think = think
        self._client: Any = None  # httpx.AsyncClient criado sob demanda

    # -- Cliente HTTP preguiçoso ------------------------------------------- #

    def _http(self) -> Any:
        if self._client is None:
            import httpx  # import lazy

            self._client = httpx.AsyncClient(base_url=self.host, timeout=self.timeout_s)
        return self._client

    # -- Tradução de tipos neutros -> payload Ollama ----------------------- #

    @staticmethod
    def _to_messages(messages: Sequence[Message]) -> list[dict[str, Any]]:
        saida: list[dict[str, Any]] = []
        for msg in messages:
            if msg.role is Role.TOOL:
                saida.append(
                    {
                        "role": "tool",
                        "content": msg.content,
                        "tool_name": msg.tool_name or "",
                    }
                )
                continue

            item: dict[str, Any] = {"role": msg.role.value, "content": msg.content}
            if msg.role is Role.ASSISTANT and msg.tool_calls:
                item["tool_calls"] = [
                    {"function": {"name": tc.name, "arguments": tc.args or {}}}
                    for tc in msg.tool_calls
                ]
            saida.append(item)
        return saida

    @staticmethod
    def _to_tools(tools: Sequence[Tool]) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                },
            }
            for t in tools
        ]

    # -- Contrato ----------------------------------------------------------- #

    async def generate(
        self,
        messages: Sequence[Message],
        *,
        system: str | None = None,
        tools: Sequence[Tool] | None = None,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
        json_mode: bool = False,
    ) -> LLMResponse:
        msgs: list[dict[str, Any]] = []
        if system:
            msgs.append({"role": "system", "content": system})
        msgs.extend(self._to_messages(messages))

        options: dict[str, Any] = {}
        if temperature is not None:
            options["temperature"] = temperature
        if max_output_tokens is not None:
            options["num_predict"] = max_output_tokens

        body: dict[str, Any] = {
            "model": self.model,
            "messages": msgs,
            "stream": False,
            # Suprime o raciocínio em modelos "thinking" (ver __init__). Chave
            # ignorada por modelos/servidores que não a conhecem.
            "think": self.think,
        }
        if options:
            body["options"] = options
        if tools:
            body["tools"] = self._to_tools(tools)
        elif json_mode:
            # Ollama só aceita 'format' quando não há ferramentas em jogo.
            body["format"] = "json"

        try:
            import httpx  # import lazy (apenas p/ tipos de exceção)

            resp = await self._http().post("/api/chat", json=body)
            resp.raise_for_status()
            data = resp.json()
        except httpx.ConnectError as exc:
            raise ProviderError(
                f"Ollama em {self.host} inacessível — `ollama serve` rodando?"
            ) from exc
        except httpx.HTTPStatusError as exc:
            raise ProviderError(
                f"Ollama respondeu {exc.response.status_code}: {exc.response.text[:200]}"
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"falha de comunicação com o Ollama: {exc}") from exc

        mensagem = data.get("message") or {}
        texto = mensagem.get("content") or ""

        tool_calls: list[ToolCall] = []
        for tc in mensagem.get("tool_calls") or []:
            fn = tc.get("function") or {}
            nome = fn.get("name")
            if not nome:
                continue
            args = fn.get("arguments", {})
            if isinstance(args, str):
                # Alguns modelos devolvem os argumentos já serializados.
                try:
                    import json

                    args = json.loads(args)
                except (ValueError, TypeError):
                    args = {"_raw": args}
            tool_calls.append(ToolCall(name=nome, args=args or {}))

        if not texto and not tool_calls:
            # Modelo de raciocínio que gastou todo o orçamento "pensando"?
            if mensagem.get("thinking") and self.think:
                logger.warning(
                    "Ollama ({}) devolveu só raciocínio (content vazio). "
                    "Aumente OLLAMA_TIMEOUT_S/num_predict ou deixe OLLAMA_THINK=false.",
                    self.model,
                )
            else:
                logger.warning("Ollama ({}) retornou mensagem vazia.", self.model)

        return LLMResponse(
            text=texto,
            tool_calls=tool_calls,
            finish_reason=data.get("done_reason"),
            raw=data,
        )

    async def aclose(self) -> None:
        """Fecha o cliente HTTP, se foi criado."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

# SINAPSE

**Tutor de estudos ancorado no material da sua disciplina.** O SINAPSE extrai os
PDFs, slides e páginas do seu Moodle e gera material de estudo **fiel à fonte** —
resumos, perguntas e respostas, flashcards, conteúdo no estilo NotebookLM e até
podcasts com dois apresentadores — entregue por um bot do Telegram, com
monitoramento de prazos herdado do projeto anterior (moodlebot).

A premissa é simples e inegociável: **nada de IA genérica**. Todo artefato é
gerado SOMENTE a partir do material indexado da disciplina, com fontes
rastreáveis (grounding). O SINAPSE **orienta o estudo — não faz a tarefa por
você** (ver _Integridade acadêmica_, abaixo).

> Projeto da disciplina — **Time 15**: Enzo Lai, Guilherme Weis, João Gabriel,
> Rafael Jaeger. **UNISC**.

---

## Pitch

Você tem a prova na sexta e 80 páginas de PDF na disciplina. O SINAPSE lê esse
material por você e devolve, sob demanda:

- **Resumo** estruturado em markdown, citando as seções de origem.
- **P&R** para auto-avaliação.
- **Flashcards** de recall ativo (frente/verso).
- **Conteúdo** (briefing doc) no estilo NotebookLM: introdução, conceitos-chave
  e seções temáticas.
- **Podcast**: um diálogo de dois apresentadores (Ana & Bruno) sintetizado em
  áudio.

E, como o antecessor moodlebot, ele **vigia seus prazos** e avisa no Telegram
(`nova`, `lembrete_24h`, `lembrete_2h`) para que **0 entrega seja esquecida**.

---

## Arquitetura OOP

O coração do projeto são **três hierarquias polimórficas**. Cada uma esconde,
atrás de uma classe abstrata, detalhes que poderiam acoplar o sistema a um SDK,
a um formato de arquivo ou a uma estratégia de geração. Trocar a implementação é
trocar a subclasse — o resto do código não muda.

### 1. Provedores de IA (`sinapse/providers/`)

```
        LLMProvider (ABC)                 TTSProvider (ABC)
        ├── GeminiLLMProvider             ├── GeminiTTSProvider   (multi-locutor nativo)
        └── OllamaLLMProvider             ├── Pyttsx3TTSProvider  (offline, zero-config)
                                          └── PiperTTSProvider    (offline, voz neural)
```

`LLMProvider` define os _template methods_ `complete()` e `generate_json()` sobre
o único método abstrato `generate()`. Os tipos de transporte (`Message`, `Tool`,
`ToolCall`, `LLMResponse`) são **neutros**: cada provedor os traduz de/para o seu
SDK. O mesmo loop de _function-calling_ do agente roda **sem alteração** sobre
Gemini ou Ollama. `TTSProvider.synthesize_dialogue()` tem uma implementação-base
que renderiza cada fala e concatena os WAVs — assim até um engine mono-locutor
produz podcasts; o Gemini sobrescreve para usar vozes múltiplas nativas.

A **`ProviderFactory`** (`factory.py`) instancia a subclasse certa a partir de
`LLM_PROVIDER` / `TTS_PROVIDER` — é onde a seleção polimórfica acontece.

### 2. Geradores de artefatos (`sinapse/tutor/`)

```
        Generator[TArtefato] (ABC)
        ├── SummaryGenerator        -> Resumo
        ├── QAGenerator             -> QA
        ├── FlashcardGenerator      -> Flashcards
        ├── ContentGenerator        -> Conteudo
        └── PodcastScriptGenerator  -> RoteiroPodcast  (depois: PodcastProducer -> Podcast)
```

Cada gerador só descreve **o que** quer do modelo (`_system_prompt`,
`_build_prompt`, `_parse`). O **como** — montar o contexto de grounding, chamar
o LLM, anexar fontes e timestamp — vive uma única vez no _template method_
`generate()`. Os geradores dependem só da abstração `LLMProvider`.

### 3. Extratores de documentos (`sinapse/moodle/extractors.py`)

```
        DocumentExtractor (ABC)
        ├── PdfExtractor   ├── DocxExtractor   ├── PptxExtractor
        ├── HtmlExtractor  └── TextExtractor
```

O `ExtractorRegistry` despacha o conteúdo binário para a subclasse certa por
sufixo de nome ou por `content-type` (Open/Closed: novo formato = nova subclasse
+ `register()`). Os parsers pesados são importados de forma _lazy_.

### Outras peças

- **Base de conhecimento** (`sinapse/knowledge/`): `KnowledgeBase` (ABC) +
  `LongContextKnowledgeBase` — concatena os materiais com cabeçalhos de fonte até
  o teto de caracteres, priorizando os mais relevantes quando há foco/_query_.
- **Persistência** (`sinapse/persistence/`): `Database` (aiosqlite) +
  `TarefaRepository`, `MaterialRepository`, `ArtefatoRepository`. Datas trafegam
  como ISO-8601 UTC na fronteira do banco.
- **Telegram** (`sinapse/telegram/`), **agendador** (`sinapse/scheduler.py`),
  **agente de grounding** (`sinapse/tutor/agent.py`) e a fachada
  **`TutorService`** que costura tudo.

Toda I/O é assíncrona; o logging usa **loguru**; datetimes são sempre _aware_ em
UTC; e importar um módulo **nunca** força um SDK pesado nem toca a rede.

---

## Setup

Pré-requisitos: Python 3.11+.

```bash
# 1. Ambiente virtual + dependências
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 2. Navegador do Playwright (extração do Moodle)
playwright install chromium          # ou use BROWSER_CHANNEL=chrome do sistema

# 3. Configuração
cp .env.example .env                 # edite com seus valores

# 4. Login institucional no Moodle (uma única vez; abre o navegador)
python scripts/first_login.py        # faça login e o storage_state é salvo

# 5. Banco de dados
python scripts/init_db.py
```

Para TTS local (podcasts offline), instale o extra: `pip install -e ".[local-tts]"`
(pyttsx3). Para Piper, baixe um modelo `.onnx` e aponte `PIPER_MODEL_PATH`.

---

## Trocando de provedor (Gemini / Ollama / TTS local)

Graças à `ProviderFactory`, **mudar de backend é mudar uma variável de ambiente**
— nenhum outro código muda.

**LLM na nuvem (Gemini):**

```env
LLM_PROVIDER=gemini
GOOGLE_API_KEY=sua_chave_do_ai_studio
GEMINI_TEXT_MODEL=gemini-2.5-flash
```

**LLM local (Ollama):**

```env
LLM_PROVIDER=ollama
OLLAMA_HOST=http://localhost:11434
OLLAMA_TEXT_MODEL=llama3.1
```

(`ollama serve` rodando e `ollama pull llama3.1` feito.)

**Voz na nuvem (Gemini, multi-locutor):**

```env
TTS_PROVIDER=gemini
GEMINI_TTS_MODEL=gemini-2.5-flash-preview-tts
GEMINI_TTS_VOICE_A=Kore
GEMINI_TTS_VOICE_B=Puck
```

**Voz offline (TTS local):**

```env
TTS_PROVIDER=local
LOCAL_TTS_ENGINE=pyttsx3      # ou: piper + PIPER_MODEL_PATH=/caminho/modelo.onnx
```

---

## Comandos do Telegram

| Comando | O que faz |
| --- | --- |
| `/start` | Apresentação do bot |
| `/ajuda` | Lista de comandos |
| `/ping` | Verifica se o bot está no ar (uptime) |
| `/materias` | Disciplinas com material indexado + tarefas pendentes |
| `/sync <curso_id>` | Extrai e indexa os materiais de uma disciplina |
| `/resumo [curso] [foco]` | Resumo fiel ao material |
| `/qa [curso]` | Perguntas e respostas de estudo |
| `/flashcards [curso]` | Cartões de recall ativo |
| `/conteudo [curso]` | Documento de estudo (estilo NotebookLM) |
| `/podcast [curso] [foco]` | Podcast de dois apresentadores (envia o áudio) |

As notificações de prazo trazem o botão **🧭 Estudar**, que abre o menu de ações
de estudo para aquela tarefa.

> O `curso_id` aparece na URL do curso no Moodle:
> `.../course/view.php?id=`**`1234`**.

---

## Como funciona o grounding

1. **Extração** (`/sync`): o `CourseHarvester` percorre as seções do curso, baixa
   cada anexo e usa o `ExtractorRegistry` para extrair o texto (PDF, DOCX, PPTX,
   HTML, TXT). Cada material vira um `Material` persistido (com `origem_url`).
2. **Montagem do contexto**: ao gerar um artefato, a `LongContextKnowledgeBase`
   concatena os materiais do curso, cada um sob um cabeçalho
   `===== FONTE: <título> (curso: <curso>) =====`, até o teto
   `KB_MAX_CONTEXT_CHARS`.
3. **Geração ancorada**: o _system prompt_ instrui o modelo a usar **somente** o
   material fornecido, citar as fontes e admitir quando o material é insuficiente
   — em vez de inventar. As fontes citadas voltam anexadas ao artefato (`Fonte`).

Há também um **agente de grounding** (`GroundingAgent`) que prova a interface
neutra de ferramentas: um loop manual de _function-calling_ que funciona
identicamente sobre Gemini e Ollama para coletar contexto direto do Moodle.

---

## Como rodar

O `RUN_MODE` decide o modo (ambos compartilham as mesmas peças de domínio):

```bash
# Bot do Telegram (poll de prazos + comandos de estudo)
RUN_MODE=telegram python main.py

# REPL no terminal (escolhe disciplina, indexa e gera artefatos no console)
RUN_MODE=terminal python main.py
```

Também disponível como módulo: `python -m sinapse`.

### Testes

```bash
pytest -q
```

Os testes usam _fakes_ de provedor (`FakeLLMProvider` / `FakeTTSProvider`) — não
tocam a rede, o Moodle nem nenhum engine de TTS.

---

## Integridade acadêmica

O SINAPSE é um **tutor**, não um _ghostwriter_. Ele lê o material da disciplina e
ajuda você a **estudar** (resumir, revisar, testar-se, ouvir) — sempre fiel à
fonte e citando de onde tirou cada afirmação. Ele **não responde provas nem
entrega tarefas no seu lugar**: a orientação existe para você aprender, não para
substituir o seu trabalho. Use com responsabilidade e respeite as regras da sua
instituição.

---

<sub>SINAPSE — Time 15 (Enzo Lai, Guilherme Weis, João Gabriel, Rafael Jaeger) ·
UNISC.</sub>

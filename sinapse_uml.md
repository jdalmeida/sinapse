# Diagramas UML e Arquitetura do SINAPSE

Este documento apresenta a especificação arquitetural e os diagramas UML do projeto **SINAPSE**, divididos em diferentes perspectivas para facilitar a compreensão. Os diagramas utilizam a notação **Mermaid**.

### Visão Geral da Arquitetura

O SINAPSE segue uma arquitetura em camadas fracamente acopladas, com inversão de dependência em relação aos provedores de IA (LLM/TTS) e à extração do Moodle.

```mermaid
flowchart TB
    subgraph UI ["Interface do Usuário"]
        bot["telegram/bot.py"]
        handlers["telegram/handlers.py"]
        term["terminal.py"]
    end

    subgraph Core ["Serviço de Tutoria & Grounding"]
        service["TutorService"]
        generators["Generators (Resumo, QA, etc.)"]
        gagent["GroundingAgent"]
        toolset["MoodleToolset"]
    end

    subgraph Domain ["Modelo de Domínio"]
        models["domain/models.py"]
    end

    subgraph Data ["Acesso a Dados & Integração"]
        kb["KnowledgeBase"]
        repo["Repositories"]
        db["persistence/database.py"]
        mreader["MoodleReader"]
        msess["MoodleSession (Playwright)"]
        harv["CourseHarvester"]
    end

    subgraph Providers ["Provedores Polimórficos de IA"]
        llm["LLMProvider (Gemini/Ollama)"]
        tts["TTSProvider (Gemini/Local)"]
    end

    %% UI to Core
    bot --> handlers
    handlers --> service
    term --> service
    handlers --> harv

    %% Core to Domain, Data & Providers
    service --> generators
    service --> kb
    service --> repo
    generators --> llm
    generators --> kb

    gagent --> llm
    gagent --> toolset
    toolset --> mreader

    %% Data to Database
    repo --> db
    harv --> mreader
    mreader --> msess
    mreader --> kb
```

O arquivo [app.py](sinapse/app.py) é o compositor central (wiring) encarregado de instanciar todas as dependências e amarrá-las no grafo da aplicação (`SinapseNucleo`).

---

### Modelo de Domínio (domain.models)

O núcleo do SINAPSE é composto por modelos Pydantic definidos em [models.py](sinapse/domain/models.py). Os modelos são desacoplados do banco de dados SQLite para permitir tráfego limpo entre as camadas.

```mermaid
classDiagram
    direction TB

    class TipoTarefa {
        <<enumeration>>
        ASSIGNMENT
        QUIZ
        FORUM
        CHOICE
        WORKSHOP
        OTHER
    }

    class StatusTarefa {
        <<enumeration>>
        PENDENTE
        ENTREGUE
        ARQUIVADA
    }

    class TipoArquivo {
        <<enumeration>>
        PDF
        DOCX
        PPTX
        HTML
        TEXT
        DESCONHECIDO
    }

    class TipoArtefato {
        <<enumeration>>
        RESUMO
        QA
        FLASHCARDS
        CONTEUDO
        PODCAST
    }

    class Curso {
        +int id
        +str moodle_id
        +str nome
        +str url
        +datetime atualizado_em
    }

    class Tarefa {
        +int id
        +str moodle_id
        +TipoTarefa tipo
        +str curso
        +str titulo
        +HttpUrl url
        +datetime prazo
        +str descricao
        +StatusTarefa status
        +datetime primeira_visualizacao
        +datetime atualizado_em
    }

    class NotificacaoEnviada {
        +int id
        +int tarefa_id
        +TipoNotif tipo_notif
        +datetime enviado_em
        +int telegram_chat_id
        +int telegram_message_id
    }

    class Material {
        +int id
        +str curso
        +str titulo
        +str origem_url
        +TipoArquivo tipo_arquivo
        +str texto
        +int n_chars
        +bool truncado
        +datetime indexado_em
    }

    class Fonte {
        +str material
        +int pagina
        +str trecho
    }

    class Artefato {
        +TipoArtefato tipo
        +str titulo
        +str curso
        +list~Fonte~ fontes
        +datetime gerado_em
    }

    class Resumo {
        +str markdown
    }

    class QA {
        +list~ParQA~ pares
    }

    class ParQA {
        +str pergunta
        +str resposta
        +Fonte fonte
    }

    class Flashcards {
        +list~Flashcard~ cartoes
    }

    class Flashcard {
        +str frente
        +str verso
        +Fonte fonte
    }

    class Conteudo {
        +str introducao
        +list~SecaoConteudo~ secoes
        +list~str~ conceitos_chave
    }

    class SecaoConteudo {
        +str titulo
        +str corpo
    }

    class Podcast {
        +RoteiroPodcast roteiro
        +str audio_path
        +float duracao_estimada_s
    }

    class RoteiroPodcast {
        +list~FalaPodcast~ falas
    }

    class FalaPodcast {
        +str locutor
        +str texto
    }

    Tarefa --> TipoTarefa
    Tarefa --> StatusTarefa
    NotificacaoEnviada --> Tarefa
    Material --> TipoArquivo
    Artefato --> TipoArtefato
    Artefato *-- Fonte
    Resumo --|> Artefato
    QA --|> Artefato
    QA *-- ParQA
    ParQA o-- Fonte
    Flashcards --|> Artefato
    Flashcards *-- Flashcard
    Flashcard o-- Fonte
    Conteudo --|> Artefato
    Conteudo *-- SecaoConteudo
    Podcast --|> Artefato
    Podcast *-- RoteiroPodcast
    RoteiroPodcast --|> Artefato
    RoteiroPodcast *-- FalaPodcast
```

---

### Tutor & Geração de Artefatos (tutor)

O sistema de tutoria e geração de artefatos é orquestrado sob o padrão **Template Method** na classe abstrata `Generator` em [tutor/base.py](sinapse/tutor/base.py).

```mermaid
classDiagram
    class TutorService {
        -LLMProvider _llm
        -TTSProvider _tts
        -MaterialRepository _materiais
        -ArtefatoRepository _artefatos
        +resumo(curso, foco) Resumo
        +qa(curso, n, foco) QA
        +flashcards(curso, n, foco) Flashcards
        +conteudo(curso, foco) Conteudo
        +podcast(curso, foco) Podcast
        -kb_do_curso(curso) LongContextKnowledgeBase
        -persistir(artefato)
    }

    class GenerationRequest {
        +str curso
        +str foco
        +int n_itens
        +str idioma
        +dict extra
    }

    class Generator~TArtefato~ {
        <<abstract>>
        +TipoArtefato tipo
        +bool uses_json
        #LLMProvider _llm
        #KnowledgeBase _kb
        +generate(request) TArtefato*
        #_system_prompt()* str
        #_build_prompt(context, request)* str
        #_parse(raw, context, request)* TArtefato
        #_finalizar(artefato, context, request)
    }

    class SummaryGenerator {
        +uses_json = False
    }

    class QAGenerator {
        +uses_json = True
    }

    class FlashcardGenerator {
        +uses_json = True
    }

    class ContentGenerator {
        +uses_json = True
    }

    class PodcastScriptGenerator {
        +uses_json = True
    }

    class PodcastProducer {
        -TTSProvider _tts
        +produce(roteiro, out_path, voices) Podcast
    }

    class GroundingAgent {
        -LLMProvider _llm
        -MoodleToolset _toolset
        +gather(curso, foco) KnowledgeBase
    }

    class MoodleToolset {
        -MoodleReader _reader
        -list~Material~ _materiais
        +tools() list~Tool~
        +dispatch(name, args) dict|list
    }

    TutorService --> SummaryGenerator
    TutorService --> QAGenerator
    TutorService --> FlashcardGenerator
    TutorService --> ContentGenerator
    TutorService --> PodcastScriptGenerator
    TutorService --> PodcastProducer

    SummaryGenerator --|> Generator
    QAGenerator --|> Generator
    FlashcardGenerator --|> Generator
    ContentGenerator --|> Generator
    PodcastScriptGenerator --|> Generator

    Generator --> GenerationRequest
    GroundingAgent --> MoodleToolset
```

A classe [GroundingAgent](sinapse/tutor/agent.py) e a [MoodleToolset](sinapse/moodle/toolset.py) implementam o loop de raciocínio agêntico (*function-calling*) para obter dinamicamente do Moodle o grounding (contexto original) de forma autônoma.

---

### Provedores de IA & Base de Conhecimento

O SINAPSE atinge alto desacoplamento ao definir contratos polimórficos de provedores em [providers/base.py](sinapse/providers/base.py). A base de conhecimento em [knowledge/base.py](sinapse/knowledge/base.py) suporta extensão para novas estratégias (como RAG).

```mermaid
classDiagram
    class LLMProvider {
        <<abstract>>
        +str name
        +str model
        +generate(messages, system, tools, temp, max_tokens, json_mode)* LLMResponse
        +complete(prompt, system, temp, max_tokens) str
        +generate_json(prompt, system, temp, max_tokens) Any
        #_parse_json(texto) Any
    }

    class GeminiLLMProvider {
        -str _api_key
        +generate(...) LLMResponse
    }

    class OllamaLLMProvider {
        -str _host
        -int _timeout_s
        -bool _think
        +generate(...) LLMResponse
    }

    class TTSProvider {
        <<abstract>>
        +str name
        +synthesize(text, voice, out_path)* AudioResult
        +synthesize_dialogue(turns, voices, out_path) AudioResult
    }

    class GeminiTTSProvider {
        -str _api_key
        -str _model
        +synthesize(...) AudioResult
    }

    class LocalTTSProvider {
        -str _engine
        -str _model_path
        +synthesize(...) AudioResult
    }

    class KnowledgeBase {
        <<abstract>>
        #list~Material~ _materiais
        +add_material(material)
        +add_materials(materiais)
        +titulos() list~str~
        +assemble_context(query, max_chars)* GroundedContext
    }

    class LongContextKnowledgeBase {
        +assemble_context(query, max_chars) GroundedContext
        -_ordenar(query) list~Material~
    }

    class GroundedContext {
        +str texto
        +list~Fonte~ fontes
        +list~str~ materiais
        +bool truncado
        +bool vazio
    }

    GeminiLLMProvider --|> LLMProvider
    OllamaLLMProvider --|> LLMProvider
    GeminiTTSProvider --|> TTSProvider
    LocalTTSProvider --|> TTSProvider
    LongContextKnowledgeBase --|> KnowledgeBase
    KnowledgeBase ..> GroundedContext
```

---

### Persistência, Scraper & Agendador

A persistência SQLite assíncrona utiliza `aiosqlite` via repositórios explícitos. O agendamento periódico é acoplado ao event loop do bot Telegram.

```mermaid
classDiagram
    class Database {
        -Path _path
        -Connection _conn
        -Lock _lock
        +connect() Connection
        +init_schema()
        +close()
    }

    class TarefaRepository {
        -Database _db
        +upsert(t) tuple~int, bool~
        +listar_pendentes() list~Tarefa~
        +obter(tarefa_id) Tarefa
        +pendentes_sem_notif(tipo) list~Tarefa~
        +precisando_lembrete(tipo, inicio, fim) list~Tarefa~
        +marcar_notificacao(tarefa_id, tipo, chat_id, msg_id) bool
    }

    class MaterialRepository {
        -Database _db
        +upsert(m) int
        +por_curso(curso) list~Material~
        +cursos() list~str~
        +contar() int
    }

    class ArtefatoRepository {
        -Database _db
        +salvar(artefato, chat_id) int
        +recentes(curso, limite) list~dict~
    }

    class MoodleSession {
        -Playwright _pw
        -Browser _browser
        -BrowserContext _context
        +start()
        +stop()
        +new_page() Page
        +request_context() APIRequestContext
        +is_logged_in() bool
    }

    class MoodleReader {
        -MoodleSession _session
        +ExtractorRegistry registry
        +listar_cursos() list~CursoMoodle~
        +obter_curso(curso_id) list~SecaoCurso~
        +obter_atividade(url_ou_cmid, tipo) AtividadeDetalhe
        +baixar_arquivo(url, max_bytes) ConteudoArquivo
    }

    class CourseHarvester {
        -MoodleReader _reader
        +harvest(curso_id, curso_nome, max_downloads) list~Material~
        +harvest_into(kb, curso_id, curso_nome, max_downloads) list~Material~
    }

    class PollScheduler {
        -MoodleSession _session
        -DashboardScraper _scraper
        -MoodleReader _reader
        -TarefaRepository _tarefa_repo
        -TelegramNotifier _notifier
        -asyncio.Lock _lock
        +tick()
        +build() AsyncIOScheduler
        -_enriquecer_enunciados(tarefas)
        -_avisar_sessao_expirada()
    }

    TarefaRepository --> Database
    MaterialRepository --> Database
    ArtefatoRepository --> Database
    MoodleReader --> MoodleSession
    CourseHarvester --> MoodleReader
    PollScheduler --> MoodleSession
    PollScheduler --> MoodleReader
    PollScheduler --> TarefaRepository
```

A extração de texto em [MoodleReader](sinapse/moodle/reader.py) é delegada a um `ExtractorRegistry` (definido em [extractors.py](sinapse/moodle/extractors.py)). Isso significa que o reader não conhece os parsers de arquivos específicos (PDF/Word/etc.), garantindo baixo acoplamento e facilidade na adição de novos tipos de arquivo.

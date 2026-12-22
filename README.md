# 🤖 MFC Bot

API intermediária em Python + bot do Telegram + Ollama para lançar e consultar
transações no [MFC (My Finance Control)](../MFC-My_Finance_Control).

```
Telegram → mfc-bot → mfc-api (FastAPI) → Ollama (JSON estruturado) → MFC (JWT)
```

- **`app/main.py`** — API intermediária (`POST /api/v1/chat`, `GET /health`)
- **`app/bot.py`** — bot do Telegram por long polling (não precisa de webhook público)
- **`app/ollama_client.py`** — chama o Ollama com JSON Schema e valida a intenção
- **`app/mfc_client.py`** — cliente do MFC com login e refresh automático de JWT
- **`app/interpreter.py`** — valida regras, resolve categoria, confirma edição/exclusão e chama o MFC
- **`app/storage.py`** — SQLite para tokens do MFC, ações pendentes por chat e idempotência

## O que o bot entende

- `Gastei 50 reais de gasolina no cartão do Inter` → despesa de R$ 50,00; procura a categoria correspondente (ex.: `Gasolina`/`Combustível`) e, se não existir, cria; a descrição fica só `Gasolina` (forma de pagamento/banco não entra)
- `Gastei 80 reais de gasolina no Posto Ipiranga no cartão Inter` → descrição `Gasolina - Posto Ipiranga` (local informado é mantido)
- `Comprei uma TV de 1200 em 10x no cartão` → despesa parcelada em 10x (valor total R$ 1.200,00), descrição `TV`
- `Recebi 3500 de salário` → receita
- `Aluguel 1500 todo mês por 12 meses` → despesa recorrente com 12 ocorrências
- `Liste meus gastos de dezembro` / `Resumo do mês`
- `Altere a transação #12 para 60 reais` / `Exclua a transação #12` → pede confirmação (`SIM`/`NÃO`)
- `Crie a categoria Gasolina (despesa)`

O bot não supõe categoria: usa uma categoria existente somente quando ela
corresponde ao item/estabelecimento. Se não houver correspondência, com
`AUTO_CREATE_CATEGORY=true` (padrão) ele cria a categoria sugerida (ex.:
`Gasolina`) e lança nela. Com `AUTO_CREATE_CATEGORY=false`, ele pergunta:
responda com o nome de uma categoria existente, `criar <nome>` ou `cancelar`.

## Pré-requisitos

1. **MFC rodando** (backend `mfc-back` e Postgres do compose do MFC).
2. **Credenciais do MFC** de um usuário com as categorias que você usa.
3. **Ollama** acessível pela rede, com um modelo baixado. Para o cenário de
   **4 GB de VRAM e 2 vCPUs**, os modelos indicados são (veja a seção
   [Modelo e recursos](#modelo-e-recursos-4-gb-de-vram--2-vcpus)):
   ```bash
   # máxima economia (~1 GB em Q4, roda folgado em 4 GB)
   ollama pull qwen2.5:1.5b-instruct
   # se precisar de mais precisão (~1,9 GB em Q4, ainda cabe em 4 GB)
   ollama pull qwen2.5:3b-instruct
   ```
4. **Token de bot do Telegram**: fale com o [@BotFather](https://t.me/BotFather),
   use `/newbot` e guarde o token.

## Passo a passo

### 1. Configurar o `.env`

```bash
cd ~/Documents/Dev/mfc-bot
cp .env.example .env
```

Edite o `.env`:

- `MFC_EMAIL` / `MFC_PASSWORD`: seu usuário do MFC.
- `OLLAMA_BASE_URL` / `OLLAMA_MODEL`:
  - Ollama em container na mesma rede Docker: `http://ollama:11434`
  - Ollama no host do homelab: `http://host.docker.internal:11434`
  - Ollama em outra máquina da rede: `http://192.168.x.x:11434`
- `TELEGRAM_BOT_TOKEN`: token do BotFather.
- `TELEGRAM_ALLOWED_CHAT_IDS`: seu chat_id (veja o passo 3).
- `MFC_BASE_URL`: `http://mfc-back:8081/api` se o bot estiver na rede Docker do MFC
  (recomendado). Alternativa: `http://host.docker.internal/api` (via nginx do MFC).
- `BOT_API_KEY`: opcional, mas recomendado — o bot envia no header `X-API-Key`
  para a API. Use uma string aleatória longa.

### 2. Rede Docker com o MFC

O MFC precisa estar acessível pelo hostname `mfc-back` dentro da rede Docker.
O `docker-compose.yml` deste projeto espera uma rede externa `mfc-net`.

**Opção A (recomendada):** adicione ao final do `docker-compose.yml` do MFC:

```yaml
networks:
  default:
    name: mfc-net
```

E recrie os containers do MFC (o volume do Postgres é preservado):

```bash
cd ~/Documents/Dev/MFC-My_Finance_Control
docker compose up -d
```

Depois crie a rede (se ainda não existir) — o compose acima já a cria ao subir,
mas garanta que ela exista:

```bash
docker network create mfc-net 2>/dev/null || true
```

**Opção B (sem mexer no MFC):** use a URL pública/local do nginx do MFC:

```env
MFC_BASE_URL=http://host.docker.internal/api
```

E ajuste a rede no `.env` para uma rede existente ou remova `networks`/`external`
do compose (não recomendado se o Ollama também estiver na rede interna).

### 3. Descobrir seu `chat_id` do Telegram

Suba apenas o bot (ele avisa o chat_id para chats não autorizados):

```bash
docker compose up -d --build mfc-api mfc-bot
docker compose logs -f mfc-bot
```

Envie qualquer mensagem para o seu bot no Telegram. Ele responderá
`⛔ Chat não autorizado. Seu chat_id é: 123456789`.
Coloque esse número em `TELEGRAM_ALLOWED_CHAT_IDS` no `.env` (deixe o
placeholder `123456789` até descobrir o seu; o campo não pode ficar vazio) e
reinicie:

```bash
docker compose restart mfc-bot
```

### 4. Subir tudo

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f
```

Teste a API de dentro da rede (o compose não expõe a porta 8000 no host):

```bash
docker compose exec mfc-api python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health').read().decode())"
```

## Rodando em outra VM/rede (bot + Ollama fora do homelab)

Quando o MFC continua no homelab e o bot vai para outra VM/rede, o bot **não
compartilha a rede Docker do MFC**. O `docker-compose.remote.yml` sobe Ollama +
API + bot em uma rede interna própria da VM, e o `MFC_BASE_URL` aponta para o MFC
pela rede/VPN.

```
Telegram (internet)
   │  long polling (saída HTTPS 443; a VM não precisa de porta aberta)
   ▼
VM do bot: mfc-bot → mfc-api → Ollama (container local)
                         │
                         └── Tailscale/WireGuard/HTTPS → nginx do MFC (homelab)
```

### 1. Deixar o MFC acessível a partir da VM

O nginx do `mfc-front` já publica a porta 80 do homelab e encaminha `/api` para
o `mfc-back`. Teste da VM:

```bash
curl -fsS http://IP_DO_HOMELAB/api/actuator/health
```

**Recomendado: Tailscale (ou WireGuard) nas duas máquinas.** O tráfego fica
criptografado, o MFC não fica exposto na internet e não é preciso abrir porta no
roteador. Instale o Tailscale no homelab e na VM, entre na mesma tailnet e use o
IP `100.x.y.z` do homelab:

```env
MFC_BASE_URL=http://100.x.y.z/api
```

Alternativas:

- **Mesma LAN/VLAN com roteamento entre as redes:** use `http://IP_DO_HOMELAB/api`.
- **Máquina remota sem VPN:** use um túnel HTTPS (ex.: Cloudflare Tunnel) e
  `MFC_BASE_URL=https://mfc.seudominio.com/api`. **Não** exponha o login do MFC
  em HTTP puro na internet.

### 2. Copiar o projeto para a VM

Da máquina atual (o `.env` não vai junto; ele será recriado):

```bash
rsync -av --exclude .env --exclude data/ ~/Documents/Dev/mfc-bot/ usuario@VM:~/mfc-bot/
```

Não é necessário copiar o banco SQLite nem as categorias: o bot faz login de
novo no MFC e as categorias/transações continuam no Postgres do homelab.

### 3. Criar o `.env` na VM

```bash
cd ~/mfc-bot
cp .env.remote.example .env
```

Ajuste:

- `MFC_BASE_URL`: endereço do MFC acessível pela VM (ex.: `http://100.x.y.z/api`).
- `MFC_EMAIL` / `MFC_PASSWORD`: mesmas credenciais do MFC usadas hoje.
- `TELEGRAM_BOT_TOKEN` / `TELEGRAM_ALLOWED_CHAT_IDS`: copie do `.env` atual.
- `BOT_API_KEY`: copie do `.env` atual (ou gere uma nova).
- `OLLAMA_BASE_URL=http://ollama:11434` e `OLLAMA_MODEL=qwen2.5:1.5b-instruct`
  (ou `3b` se a VM aguentar).

### 4. Parar o bot local antes de subir o remoto

Os dois não podem fazer polling com o mesmo token ao mesmo tempo (o Telegram
retorna conflito `409`). Na máquina atual:

```bash
cd ~/Documents/Dev/mfc-bot
docker compose -f docker-compose.yml -f docker-compose.local.yml stop mfc-bot
```

### 5. Subir na VM e baixar o modelo

Sem GPU (CPU):

```bash
cd ~/mfc-bot
docker compose -f docker-compose.remote.yml up -d --build
docker compose -f docker-compose.remote.yml exec ollama ollama pull qwen2.5:1.5b-instruct
```

Com GPU NVIDIA (requer `nvidia-container-toolkit` instalado na VM):

```bash
docker compose -f docker-compose.remote.yml -f docker-compose.gpu.yml up -d --build
docker compose -f docker-compose.remote.yml exec ollama ollama pull qwen2.5:1.5b-instruct
```

Se a VM tiver 2 vCPUs e você quiser deixar o Ollama usar todos os cores,
remova `cpus: 2.0` do `docker-compose.remote.yml`.

### 6. Conferir

```bash
docker compose -f docker-compose.remote.yml ps
docker compose -f docker-compose.remote.yml logs -f mfc-bot
```

- `mfc-bot` deve logar `Conectado ao Telegram como @seu_bot`.
- Envie uma mensagem de teste no Telegram.
- A VM precisa apenas de **saída** para `api.telegram.org` (HTTPS 443) e para o
  endereço do MFC. Nenhuma porta de entrada precisa ser aberta nela.
- O Ollama e a API ficam sem portas publicadas no host, acessíveis só na rede
  interna do compose.

## Testando a API intermediária

O endpoint `/api/v1/chat` fica exposto apenas na rede Docker. Para testar do
host, adicione temporariamente ao serviço `mfc-api` no `docker-compose.yml`:

```yaml
ports:
  - "127.0.0.1:8000:8000"
```

E rode `docker compose up -d mfc-api`. Depois:

```bash
curl -X POST http://127.0.0.1:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: SUA_CHAVE" \
  -d '{"text":"Gastei 50 reais de gasolina no cartão do Inter","chat_id":"123456789","update_id":1}'
```

Resposta:

```json
{
  "reply": "✅ Despesa inserida #42: Gasolina — R$ 50,00 em 21/12/2026 | Gasolina",
  "action": "create_transaction",
  "ok": true
}
```

Se `BOT_API_KEY` estiver vazio no `.env`, remova o header `X-API-Key`.

## Rodando os testes

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q
```

Ou via Docker:

```bash
docker build -t mfc-bot:local .
docker run --rm -v "$PWD":/src -w /src --entrypoint sh mfc-bot:local \
  -c "pip install -q pytest && python -m pytest -q"
```

## Modelo e recursos (4 GB de VRAM / 2 vCPUs)

| Modelo | Tamanho (Q4) | VRAM usada aprox. (ctx 4096) | Observação |
|---|---:|---:|---|
| `qwen2.5:1.5b-instruct` | ~1,0 GB | ~1,5 GB | **Padrão do projeto.** Mais rápido, sobra VRAM; melhor escolha para 2 vCPUs |
| `qwen2.5:3b-instruct` | ~1,9 GB | ~2,5 GB | Mais preciso em datas/categorias; ainda cabe em 4 GB |
| `qwen2.5:7b-instruct` | ~4,7 GB | > 4 GB | **Não usar**: estoura a VRAM e cai para CPU (muito lento) |
| `qwen2.5:0.5b-instruct` | ~0,4 GB | ~0,8 GB | Cabe, mas erra muito em português/JSON; não recomendado |

Recomendação prática:

1. Comece com `OLLAMA_MODEL=qwen2.5:1.5b-instruct` (padrão do `.env.example`).
2. Se erros de interpretação incomodarem, troque para `qwen2.5:3b-instruct`.
3. Teste com mensagens reais no Telegram (`Gastei 50 reais...`, `Comprei 1200 em 10x`, `Ontem paguei 30 de almoço`).

O projeto já limita o consumo do modelo via requisição:

```env
OLLAMA_NUM_CTX=4096       # contexto máximo
OLLAMA_NUM_PREDICT=256    # máximo de tokens gerados por resposta
OLLAMA_KEEP_ALIVE=5m      # libera a VRAM após 5 min sem uso
```

Se você administra o Ollama, configure também **no serviço do Ollama** para
evitar múltiplos contextos na VRAM (variáveis do servidor, não do bot):

```env
OLLAMA_NUM_PARALLEL=1
OLLAMA_MAX_LOADED_MODELS=1
OLLAMA_CONTEXT_LENGTH=4096
```

Exemplo em container:

```yaml
services:
  ollama:
    image: ollama/ollama
    environment:
      OLLAMA_NUM_PARALLEL: "1"
      OLLAMA_MAX_LOADED_MODELS: "1"
      OLLAMA_CONTEXT_LENGTH: "4096"
    # ...
```

Em instalação via systemd, use `systemctl edit ollama` e adicione:

```ini
[Service]
Environment="OLLAMA_NUM_PARALLEL=1"
Environment="OLLAMA_MAX_LOADED_MODELS=1"
Environment="OLLAMA_CONTEXT_LENGTH=4096"
```

Depois: `sudo systemctl daemon-reload && sudo systemctl restart ollama`.

## Segurança

- **Allowlist obrigatória**: o bot não inicia sem `TELEGRAM_ALLOWED_CHAT_IDS`.
- **`BOT_API_KEY`**: protege a API intermediária contra chamadas de outros
  containers/hosts da rede.
- **Tokens do MFC** ficam no SQLite do volume `mfc_bot_data` (nada no `.env` é
  impresso nos logs; URLs do Telegram com token não são logadas).
- **Confirmação obrigatória** para `PUT` e `DELETE`.
- **Idempotência**: cada `update_id` do Telegram é processado uma única vez e a
  resposta fica em cache no SQLite (retries não duplicam lançamentos).

## Limitações conhecidas / próximos passos

- **Conta/banco**: o MFC não tem campo de conta; forma de pagamento/banco não
  entra na descrição (a descrição guarda só item + local, se informado). Se
  quiser filtrar por conta/banco, é preciso adicionar o campo no MFC (migration
  + entidade + DTO + front) e no payload daqui.
- **Edição de parceladas/recorrentes**: o `PUT` do MFC altera só a transação
  selecionada (mantendo o vínculo ao grupo); mudar o grupo inteiro não é suportado.
- **Categorias**: categorias são por usuário no MFC; use as credenciais do seu
  usuário (ou replique as categorias no usuário do bot).
- **Webhook**: o bot usa long polling; para produção com mais volume dá para
  trocar por webhook com segredo e HTTPS.
- **Prune do cache**: a tabela `processed_updates` cresce com o tempo; se
  necessário, adicione uma rotina de limpeza de registros antigos.

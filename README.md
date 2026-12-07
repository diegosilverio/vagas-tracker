# Vagas Tracker

Confere todo dia às 8h os sistemas de vagas de ~55 empresas que contratam remoto na América Latina
e te avisa por e-mail **só quando aparece uma vaga nova** de design que passa nos seus filtros.

## Como funciona

1. O GitHub Actions roda `tracker.py` uma vez por dia (`.github/workflows/vagas.yml`).
2. O script lê as vagas direto do sistema de cada empresa (Greenhouse, Lever, Ashby, Workable, Gupy, BambooHR, Nodi, InHire ou a própria página de vagas),
   sem raspar sites.
3. Filtra pelo cargo e pelo local definidos em `config.yml`.
4. Compara com `data/seen.json` (as vagas que já tinham aparecido) e separa as novas.
5. Se tiver vaga nova, abre uma **issue** neste repositório atribuída a você. O GitHub te manda essa
   issue por e-mail, com links para cada vaga.

Na primeira execução, a issue lista todas as vagas que já estão abertas. Depois disso, só as novas.

## Configurar (uma vez só)

1. **Repositório privado**: deixe este repositório como *Private* (os minutos grátis do Actions sobram:
   isto usa ~1 minuto por dia).
2. **E-mail ligado**: em github.com → Settings → Notifications, confirme que *Email* está marcado em
   **Participating, @mentions and custom**. É assim que a issue chega na sua caixa.
3. **Primeira execução**: aba *Actions* → *Vagas diárias* → **Run workflow**. Em ~1 minuto chega a
   primeira issue.

### Opcional: e-mail direto em vez de (ou além de) issue

Se preferir um e-mail "normal", cadastre em Settings → Secrets and variables → Actions:

- `SMTP_USERNAME`: seu Gmail
- `SMTP_PASSWORD`: uma *senha de app* do Google (myaccount.google.com/apppasswords), não a sua senha normal
- `EMAIL_TO`: o e-mail que vai receber

Para outro provedor, troque `server_address`/`server_port` no workflow.

## Ajustar

- **Filtros** → `config.yml`: termos de cargo, termos excluídos e regras de local.
- **Empresas** → `companies.yml`: o próprio arquivo explica como descobrir o sistema e o *slug* de uma
  empresa nova pelo link da página de vagas.
- **Horário** → linha `cron` do workflow (em UTC; 11:07 UTC = 08:07 em Brasília).
- Testar localmente: `pip install pyyaml && python tracker.py --dry-run` (não salva histórico).

Se alguma empresa trocar de sistema de vagas, ela aparece em "Não consegui ler" no fim da issue.

## Empresas que ficaram de fora

Estas não publicam as vagas num sistema que dê para ler de forma confiável (páginas próprias, Workday
ou similares). Para elas, use alerta de vagas no LinkedIn ou um monitor de página como Visualping:

Ualá, Mercado Bitcoin, Pipefy, Clip, Doist.

Deel, Automattic, Rappi, Globant, Shopify, Hotmart, Tractian, CloudWalk e FullStack Labs são lidas direto da página de vagas delas. Se uma dessas páginas mudar de
formato, a empresa aparece em "Não consegui ler" no fim da issue.

# Recebimento dos leads do quiz (voceetodomundo.com.br)

O quiz já monta o lead completo (e-mail, nome, respostas, perfil, UTMs e consentimento),
mas hoje não envia para lugar nenhum (`LEAD.endpoint: null` em `js/config.js`).
Este guia liga o envio a uma aba **"Leads Quiz"** da planilha
`Dashboard | Férias sem caverna` e instala o Pixel da Meta.

> A aba **"Leads"** (gid 0) continua sendo a do Meta Ads (Adveronix). Não misturar.

---

## Parte 1 — Planilha (você faz)

1. Na planilha: **Extensões → Apps Script**.
2. Na lateral, **Arquivos → +  → Script**, nome `LeadsQuiz` (não apague o `Código.gs`).
3. Cole o código abaixo e **Salve**.
4. No seletor de função, escolha **`configurarLeadsQuiz`** e clique **Executar** (autorize).
   → cria a aba "Leads Quiz" com o cabeçalho.
5. **Implantar → Nova implantação → ⚙️ → App da Web**:
   - Descrição: `Leads do quiz`
   - Executar como: **Eu**
   - Quem pode acessar: **Qualquer pessoa**
   - **Implantar** → copie a **URL do app da Web** (termina em `/exec`).
6. Mande essa URL para quem cuida do site (Parte 2).

> Se editar o script depois: **Implantar → Gerenciar implantações → ✏️ → Versão: Nova versão**
> (assim a URL continua a mesma).

```javascript
// ===== Leads do quiz -> aba "Leads Quiz" =====
const ABA_LEADS_QUIZ = 'Leads Quiz';
// Nome do filho(a) é dado de menor (LGPD art. 14). Só mude para true se o e-mail
// personalizado realmente precisar dele.
const GRAVAR_NOME_FILHO = false;

const CABECALHO_LEADS_QUIZ = [
  'Data', 'Email', 'Nome', 'Nome do filho', 'Gênero', 'Idade', 'Cenário', 'Sintoma',
  'Gatilho', 'Medo', 'Compromisso', 'Perfil', 'Código resultado',
  'utm_source', 'utm_medium', 'utm_campaign', 'utm_content', 'utm_term', 'fbclid', 'src',
  'Consentimento versão', 'Consentimento data'
];

function configurarLeadsQuiz() {
  const ss = SpreadsheetApp.getActive();
  let sh = ss.getSheetByName(ABA_LEADS_QUIZ);
  if (!sh) sh = ss.insertSheet(ABA_LEADS_QUIZ);
  if (sh.getLastRow() === 0) {
    sh.getRange(1, 1, 1, CABECALHO_LEADS_QUIZ.length).setValues([CABECALHO_LEADS_QUIZ]);
  }
  sh.setFrozenRows(1);
  sh.getRange(1, 1, 1, CABECALHO_LEADS_QUIZ.length).setFontWeight('bold');
  SpreadsheetApp.getUi().alert('Aba "' + ABA_LEADS_QUIZ + '" pronta. Agora: Implantar → Nova implantação → App da Web.');
}

function doPost(e) {
  const lock = LockService.getScriptLock();
  try {
    const p = JSON.parse((e && e.postData && e.postData.contents) || '{}');
    const email = String(p.email || '').trim().toLowerCase();
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(email)) return resposta({ ok: false, erro: 'email inválido' });

    const r = p.quiz_answers || {};
    const a = p.attribution || {};
    const linha = [
      Utilities.formatDate(new Date(), 'America/Sao_Paulo', 'yyyy-MM-dd HH:mm:ss'),
      email,
      p.first_name || '',
      GRAVAR_NOME_FILHO ? (p.child_name || '') : '',
      r.genero || '', r.idade || '', r.cenario || '', r.sintoma || '',
      r.gatilho || '', r.medo || '', r.compromisso || '',
      p.quiz_profile || '', p.result_code || '',
      a.utm_source || '', a.utm_medium || '', a.utm_campaign || '', a.utm_content || '', a.utm_term || '',
      a.fbclid || '', a.src || '',
      p.consent_version || '', p.consent_at || ''
    ];

    lock.waitLock(10000);
    const ss = SpreadsheetApp.getActive();
    const sh = ss.getSheetByName(ABA_LEADS_QUIZ) || ss.insertSheet(ABA_LEADS_QUIZ);
    if (sh.getLastRow() === 0) sh.getRange(1, 1, 1, CABECALHO_LEADS_QUIZ.length).setValues([CABECALHO_LEADS_QUIZ]);
    sh.appendRow(linha);
    return resposta({ ok: true });
  } catch (err) {
    return resposta({ ok: false, erro: String(err) });
  } finally {
    try { lock.releaseLock(); } catch (_) {}
  }
}

function doGet() { return resposta({ ok: true, servico: 'leads-quiz' }); }

function resposta(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
```

### Valores gravados nas colunas de resposta

| Coluna | Valores possíveis |
|---|---|
| Gênero | `filho` · `filha` |
| Idade | `<11` · `11` · `12` · `13` · `14` · `15` · `16` · `17+` |
| Cenário | `viagem` · `casa` · `sozinho` · `misto` |
| Sintoma | `monossilabos` · `defensiva` · `concorda-pra-sair` · `superficial` |
| Gatilho | `conselho` · `perguntas` · `volta-pro-celular` · `discussao` |
| Medo | `quarto-10h` · `viagem-cada-um-na-tela` · `estranhos` · `coisa-de-crianca` |
| Compromisso | `sim` · `sim-se-ele-topar` · `talvez` |
| Perfil | `blindado-do-quarto` · `alergico-a-interrogatorio` · `conectado-distante` |

---

## Parte 2 — Site (mensagem pronta para o Claude que cuida do site)

> Copie o bloco abaixo, troque `URL_DO_APP_DA_WEB` pela URL da Parte 1 e envie.

```text
Preciso de 3 alterações no site do quiz (voceetodomundo.com.br):

1) js/config.js — no objeto LEAD, trocar:
     endpoint: null,
   por:
     endpoint: 'URL_DO_APP_DA_WEB',

2) js/app.js — na função sendLead(), trocar o fetch para não disparar preflight de CORS
   (o Google Apps Script não responde OPTIONS):
     fetch(LEAD.endpoint, {
       method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload), keepalive: true,
     })
   por:
     fetch(LEAD.endpoint, {
       method: 'POST', mode: 'no-cors', headers: { 'Content-Type': 'text/plain;charset=utf-8' },
       body: JSON.stringify(payload), keepalive: true,
     })

3) index.html — dentro do <head>, no lugar do comentário "[A DEFINIR] Tracking real",
   colar o código base do Meta Pixel (ID 1811583033464771):

   <!-- Meta Pixel -->
   <script>
   !function(f,b,e,v,n,t,s){if(f.fbq)return;n=f.fbq=function(){n.callMethod?
   n.callMethod.apply(n,arguments):n.queue.push(arguments)};if(!f._fbq)f._fbq=n;
   n.push=n;n.loaded=!0;n.version='2.0';n.queue=[];t=b.createElement(e);t.async=!0;
   t.src=v;s=b.getElementsByTagName(e)[0];s.parentNode.insertBefore(t,s)}(window,
   document,'script','https://connect.facebook.net/en_US/fbevents.js');
   fbq('init', '1811583033464771');
   fbq('track', 'PageView');
   </script>
   <noscript><img height="1" width="1" style="display:none"
   src="https://www.facebook.com/tr?id=1811583033464771&ev=PageView&noscript=1"/></noscript>
   <!-- End Meta Pixel -->

   Não precisa mexer em js/tracking.js: ele já chama fbq('track', 'Lead' | 'InitiateCheckout' |
   'ViewContent') e fbq('trackCustom', 'QuizStart' | 'QuizStep_N' | 'QuizComplete' ...) quando
   o pixel está carregado. O e-mail continua sem ir para o pixel.

Depois de publicar, teste: abrir o site com ?utm_source=teste&utm_campaign=teste, responder o
quiz, informar um e-mail e conferir se a linha apareceu na aba "Leads Quiz" da planilha com as
UTMs preenchidas. No Gerenciador de Eventos da Meta (Testar eventos), conferir PageView,
QuizStart, QuizComplete e Lead.
```

---

## Parte 3 — Meta (você faz)

- **Gerenciador de Eventos → Pixel 1811583033464771 → Testar eventos**: rode o quiz e confira
  `PageView`, `QuizStart`, `QuizComplete` e **`Lead`**.
- Para otimizar campanha por lead do quiz, use a conversão **Lead** (evento padrão).
- Para a coluna `Leads` do Adveronix (aba "Leads") refletir esse evento, mantenha o campo
  **Leads** na consulta — ele passa a contar o `Lead` do pixel.

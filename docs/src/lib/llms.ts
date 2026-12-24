import type { Node } from "fumadocs-core/page-tree";
import { i18n } from "./i18n";
import { loadOperations, operationSummary } from "./openapi-markdown";
import type { OperationRef } from "./openapi-markdown";
import { apiUrl, dashboardUrl, sandboxApiUrl, siteUrl } from "./site";
import { getLLMText, pageMarkdownUrl, pageOperationId, source } from "./source";

/** English first: it is what most models and tools will read. */
export const llmsLanguages = ["en", "ru"] as const;

const sectionTitle: Record<string, string> = {
  en: "Docs (English)",
  ru: "Документация (Русский) — guides only, the API reference is in English",
};

export const markdownHeaders = {
  "Content-Type": "text/markdown; charset=utf-8",
};

export function notFoundResponse() {
  return new Response("Not found\n", { status: 404 });
}

export function isDocsLanguage(lang: string) {
  return (i18n.languages as readonly string[]).includes(lang);
}

const intro = `# FragAPI

> FragAPI is an open-source HTTP API for Fragment. Buy Telegram Stars and Premium by username, look up Telegram gift models and fund a prepaid USDT balance with USDT on TON or with GRAM.

## Basics

- Base URL: \`${apiUrl}/v1\`. Sandbox environment: \`${sandboxApiUrl}/v1\`; its responses carry the \`X-Frag-Sandbox: 1\` header.
- Auth: send \`Authorization: Bearer <API token>\`. Create a named token at ${dashboardUrl}/dashboard/api-tokens. Expiry is optional. \`GET /v1/deposits/\` requires a dashboard session, not an API token.
- JSON fields use camelCase. In purchase bodies, \`username\` accepts a bare name, \`@name\` or a \`https://t.me/name\` URL. \`showSender\` defaults to \`false\`.

## Typical flow

1. \`GET /v1/users/me\`: read \`balance\` in \`balanceCurrency\` (\`ton\` before migration, \`usdt\` afterwards). Wait for \`usdt\` before buying or depositing. \`owedBalance\` is outstanding USDT, not additional purchasing power. A restoration moves funds from \`owedBalance\` to \`balance\` without a deposit.
2. If needed, request a deposit (see below). Check the available balance again before buying.
3. Check the recipient with \`GET /v1/stars/recipient/{username}\` or \`GET /v1/premium/recipient/{username}\`.
4. A real purchase uses \`POST /v1/stars/buy\` with \`{"username":"<username>","quantity":50}\` or \`POST /v1/premium/buy\` with \`{"username":"<username>","months":3}\`. Replace \`<username>\` with the verified recipient. Save \`transactionId\`, \`messageHash\` and \`amount\`. If the outcome is unclear, check history before retrying.
5. \`GET /v1/transactions\`: read \`items\` and \`pagination\`. \`amount\` is the debit from \`balance\` in \`currency\` (older purchases may be in GRAM (\`ton\`)). \`commissionFromOwed\` is the separate USDT debit from \`owedBalance\`.

For each purchase, including each successful bulk item, the service fee is calculated on the price plus a 0.03 USDT network fee. \`owedBalance\` covers the service fee first. Only the price, network fee and remaining service fee come from \`balance\`.

## Deposits

TON is the network; GRAM is the native coin. Keep the API currency code \`ton\`, paths and field names such as \`tonAmount\` unchanged. One GRAM is 1,000,000,000 nanoGRAM.

Pass \`amount\` in the query string, not a JSON body. Request fresh details for every transfer. Send the exact returned amount only once. Do not send funds on \`503\`.

- USDT on TON: verify \`jettonMasterAddress\`. \`POST /v1/deposits/usdt/memo?amount=10\` returns an amount in USDT (truncated to six decimals). Send it to \`address\` with \`memo\` and a nonzero forward GRAM amount for notification.
- \`POST /v1/deposits/usdt?amount=10\` returns \`amount\` in USDT base units. Send \`payload\` to your own USDT jetton wallet with \`tonAmount\` nanoGRAM for gas, not directly to \`destination\`.
- GRAM: \`POST /v1/deposits/ton/memo?amount=1\` returns GRAM and a memo. \`POST /v1/deposits/ton?amount=1\` returns nanoGRAM and a payload. Both accept up to nine decimals in GRAM. Send to \`address\` and wait for the verified STON.fi swap. Do not resend while \`converting\`. The USDT credit is the actual swap receipt less estimated gas.
- Dashboard history omits pending requests. \`amount\` is in the original \`currency\`; \`creditedAmount\` is the USDT credit, or null before settlement and for legacy GRAM credits.

## Limits

- Stars: 50 to 10,000,000 per purchase.
- Premium: 3, 6 or 12 months.
- Bulk Stars: 1 to 100 recipients in \`POST /v1/stars/buy/bulk\`. Send an \`items\` array of Stars purchase objects. It responds \`202\` right away; poll \`GET /v1/stars/buy/bulk/{id}\` through \`pending\` and \`charged\` until \`status\` is \`done\`, then read each item's \`result\` or \`error\`. Only the items that were bought are charged.
- Production limits per account: 90 buy requests per minute across purchase endpoints and 500 other requests per minute, including bulk status polls. Going over the buy limit blocks buying for 5 minutes.
- Lists are paginated: \`page\` starts at 1, \`limit\` is 10 by default and 100 at most.

## Errors

Most API errors are \`{"error": "<name>", "detail": "<what went wrong>"}\`:

- \`400 BadRequest\`: the request can't be done; \`detail\` says why.
- \`400 InsufficientFunds\`: the balance is too low; \`detail\` has the amount needed.
- \`401 Unauthorized\`: missing, invalid or expired token. Missing scope also returns \`401\` (\`InsufficientScopeError\`).
- \`404 ResourceNotFound\`: for example, a username that does not exist.
- \`422 RequestValidationError\`: the request is malformed; \`detail\` is a list of field errors.
- \`429\`: rate limited, with no JSON body. Retry later.
- \`503\`: temporarily unavailable. Honor \`Retry-After\` if present.

## Example: check the balance without buying

\`\`\`bash
curl "${apiUrl}/v1/users/me" \\
  -H "Authorization: Bearer $FRAGAPI_TOKEN"
\`\`\`

## Python SDK

- [fragapi on PyPI](https://pypi.org/project/fragapi/): official async client, \`pip install fragapi\`, Python 3.10+.
- [SDK source](https://github.com/apelsynca/fragapi-python): one \`FragAPI\` client with a method per endpoint (\`get_me\`, \`get_stars_recipient\`, \`buy_stars\`, \`buy_stars_bulk\`, \`wait_buy_stars_bulk\`, \`buy_premium\`, \`request_ton_deposit\`, \`list_transactions\`, ...).
- [SDK examples](https://github.com/apelsynca/fragapi-python/tree/main/examples/): runnable scripts for each area.

\`\`\`python
import asyncio

from fragapi import FragAPI


async def main() -> None:
    fragapi = FragAPI(token="YOUR_API_TOKEN")
    me = await fragapi.get_me()
    print(me.balance)


asyncio.run(main())
\`\`\``;

function link(title: string, url: string) {
  return `[${title.replace(/([[\]])/g, "\\$1")}](${url})`;
}

/**
 * `operations` describes the API pages; without it they are left out, which
 * is what the non-English lists want: the API reference is not translated.
 */
function listTree(
  nodes: Node[],
  lang: string,
  operations: Map<string, OperationRef> | undefined,
  indent = 0,
): string[] {
  const prefix = "  ".repeat(indent);
  const out: string[] = [];

  for (const node of nodes) {
    if (node.type === "page") {
      const page = source.getNodePage(node, lang);
      if (!page) continue;

      const operationId = pageOperationId(page);
      if (operationId && !operations) continue;
      const operation = operationId ? operations?.get(operationId) : undefined;
      const description = operation
        ? operationSummary(operation)
        : (page.data.description ?? "");
      const item = `${prefix}- ${link(page.data.title, pageMarkdownUrl(page))}`;
      out.push(description ? `${item}: ${description}` : item);
    } else if (node.type === "folder") {
      const children = node.index
        ? [node.index, ...node.children]
        : node.children;
      const items = listTree(children, lang, operations, indent + 1);
      if (items.length === 0) continue;
      out.push(
        `${prefix}- ${typeof node.name === "string" ? node.name : ""}`,
        ...items,
      );
    }
  }
  return out;
}

/** `llms.txt`: what the service is, plus a link to every page as Markdown. */
export async function buildLLMsIndex() {
  const { operations } = await loadOperations();
  const out = [intro];

  for (const lang of llmsLanguages) {
    const tree = source.getPageTree(lang);
    const isMain = lang === llmsLanguages[0];
    out.push(
      `## ${sectionTitle[lang]}`,
      listTree(tree.children, lang, isMain ? operations : undefined).join("\n"),
    );
  }

  out.push(
    "## Optional",
    [
      `- ${link("Full docs in one file (English)", `${siteUrl}/llms-full.txt`)}: every page above, concatenated`,
      `- ${link("Full docs in one file (Russian)", `${siteUrl}/ru/llms-full.txt`)}`,
      `- ${link("OpenAPI spec", `${apiUrl}/openapi.json`)}: machine-readable schema of every endpoint`,
      `- ${link("Dashboard", dashboardUrl)}: balance, API tokens, transactions`,
      `- ${link("Source code", "https://github.com/apelsynca/fragapi")}: the service itself, open source`,
      `- ${link("Telegram channel", "https://t.me/frag_api")}: news and important notifications`,
      `- ${link("Telegram chat", "https://t.me/fragapichat")}: questions and ideas`,
    ].join("\n"),
  );

  return out.join("\n\n") + "\n";
}

/** `llms-full.txt`: the intro and every page of one language in one file. */
export async function buildLLMsFull(lang: string) {
  // Guides first, then the API reference, in sidebar order.
  const pages = source.getPages(lang);
  const order = new Map<string, number>();
  const visit = (nodes: Node[]) => {
    for (const node of nodes) {
      if (node.type === "page") order.set(node.url, order.size);
      else if (node.type === "folder") {
        if (node.index) order.set(node.index.url, order.size);
        visit(node.children);
      }
    }
  };
  visit(source.getPageTree(lang).children);
  pages.sort(
    (a, b) => (order.get(a.url) ?? Infinity) - (order.get(b.url) ?? Infinity),
  );

  const texts = await Promise.all(pages.map(getLLMText));
  return [intro, ...texts].join("\n\n---\n\n") + "\n";
}

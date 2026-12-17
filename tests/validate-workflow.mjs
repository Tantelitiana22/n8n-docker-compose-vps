import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';

const ROOT = path.resolve(import.meta.dirname, '..');
const WORKFLOW_DIR = path.join(ROOT, 'workflows', 'data-engineering-prospecting');
const WORKFLOW_PATH = path.join(WORKFLOW_DIR, 'workflow.json');
const OPP_CSV_PATH = path.join(WORKFLOW_DIR, 'templates', 'opportunites-headers.csv');
const CTC_CSV_PATH = path.join(WORKFLOW_DIR, 'templates', 'contacts-headers.csv');

const workflow = JSON.parse(fs.readFileSync(WORKFLOW_PATH, 'utf8'));
const oppHeaders = fs.readFileSync(OPP_CSV_PATH, 'utf8').trim().split(',');
const ctcHeaders = fs.readFileSync(CTC_CSV_PATH, 'utf8').trim().split(',');

const nodeByName = new Map(workflow.nodes.map((n) => [n.name, n]));

function runCodeNode(nodeName, inputItems = [], nodeOutputs = {}) {
  const node = nodeByName.get(nodeName);
  assert.ok(node, `Node not found: ${nodeName}`);
  assert.equal(node.type, 'n8n-nodes-base.code', `Node is not a Code node: ${nodeName}`);
  const jsCode = node.parameters?.jsCode;
  assert.equal(typeof jsCode, 'string', `Missing jsCode on ${nodeName}`);

  const $input = {
    all: () => inputItems,
    first: () => inputItems[0],
  };

  const $ = (targetName) => {
    const items = nodeOutputs[targetName];
    if (!items) {
      throw new Error(`Mock output missing for node "${targetName}"`);
    }
    return {
      all: () => items,
      first: () => items[0],
    };
  };

  const wrapped = `(function($input, $, $json) {\n${jsCode}\n})`;
  const fn = vm.runInNewContext(wrapped, {
    URL,
    Date,
    Math,
    JSON,
    Set,
    Map,
    Array,
    Object,
    String,
    Number,
    Boolean,
    RegExp,
    Error,
    encodeURIComponent,
    unescape,
  });

  return fn($input, $, inputItems[0]?.json || {});
}

test('1. Validation structurelle du workflow JSON n8n', () => {
  assert.equal(workflow.name, 'Veille & Prospection Freelance Data Engineering');
  assert.equal(workflow.active, false);
  assert.equal(workflow.settings?.executionOrder, 'v1');
  assert.equal(workflow.settings?.timezone, 'Europe/Paris');

  const seenIds = new Set();
  const seenNames = new Set();

  for (const node of workflow.nodes) {
    assert.ok(node.id, `Missing id on node ${node.name}`);
    assert.ok(!seenIds.has(node.id), `Duplicate node id: ${node.id}`);
    seenIds.add(node.id);

    assert.ok(node.name, 'Node missing name');
    assert.ok(!seenNames.has(node.name), `Duplicate node name: ${node.name}`);
    seenNames.add(node.name);

    assert.ok(Array.isArray(node.position) && node.position.length === 2, `Invalid position on ${node.name}`);
    assert.equal(typeof node.position[0], 'number');
    assert.equal(typeof node.position[1], 'number');

    if (node.type === 'n8n-nodes-base.code') {
      const code = node.parameters?.jsCode || '';
      assert.ok(!/\brequire\s*\(/.test(code), `Forbidden require() in Code node ${node.name}`);
      assert.ok(!/^\s*import\s+/m.test(code), `Forbidden import in Code node ${node.name}`);
    }
  }

  // Vérifier que toutes les connexions pointent vers des nœuds existants
  const incoming = new Set();
  const outgoing = new Set();
  for (const [srcName, srcConns] of Object.entries(workflow.connections)) {
    assert.ok(nodeByName.has(srcName), `Connection source does not exist: ${srcName}`);
    for (const branchList of Object.values(srcConns)) {
      for (const branch of branchList) {
        for (const edge of branch) {
          assert.ok(nodeByName.has(edge.node), `Connection target does not exist: ${edge.node}`);
          outgoing.add(srcName);
          incoming.add(edge.node);
        }
      }
    }
  }

  // Aucun nœud actif orphelin (hors Sticky Notes, Triggers et Webhook désactivé)
  const allowedRoots = new Set([
    'Schedule Trigger (08h00)',
    'Manual Trigger (Test)',
    'Error Trigger',
    'Webhook - Sources Externes (Optionnel)',
  ]);
  for (const node of workflow.nodes) {
    if (node.type === 'n8n-nodes-base.stickyNote') continue;
    if (allowedRoots.has(node.name)) continue;
    assert.ok(incoming.has(node.name), `Orphan active node without incoming edge: ${node.name}`);
  }

  // Vérifier l'authentification Service Account sur tous les nœuds Google Sheets
  const gsNodes = workflow.nodes.filter((n) => n.type === 'n8n-nodes-base.googleSheets');
  assert.equal(gsNodes.length, 3, 'Expected 3 Google Sheets nodes');
  for (const gs of gsNodes) {
    assert.equal(gs.parameters?.authentication, 'serviceAccount', `Expected serviceAccount auth on ${gs.name}`);
    assert.ok(gs.credentials?.googleApi, `Expected googleApi credential on ${gs.name}`);
    assert.equal(gs.credentials?.googleSheetsOAuth2Api, undefined, `Unexpected OAuth2 credential on ${gs.name}`);
  }

  // Aucun secret réel dans le JSON exporté
  const rawText = JSON.stringify(workflow);
  assert.ok(!/sk-or-v1-[a-zA-Z0-9]{10,}/.test(rawText), 'Real OpenRouter key detected in workflow JSON');
  assert.ok(!/GOCSPX-[a-zA-Z0-9_-]{10,}/.test(rawText), 'Real Google OAuth secret detected in workflow JSON');
  assert.ok(!/BEGIN (?:RSA )?PRIVATE KEY/.test(rawText), 'Real private key detected in workflow JSON');
});

test('2. Validation des en-têtes CSV Google Sheets', () => {
  assert.deepEqual(oppHeaders, [
    'id_opportunite',
    'date_detection',
    'statut',
    'type_opportunite',
    'score_pertinence',
    'entreprise',
    'titre_ou_signal',
    'stack_detectee',
    'resume_besoin',
    'angle_approche_freelance',
    'nb_contacts',
    'source_url',
    'notes_suivi',
  ]);

  assert.deepEqual(ctcHeaders, [
    'id_contact',
    'id_opportunite',
    'entreprise',
    'type_opportunite',
    'score_pertinence',
    'statut_contact',
    'priorite',
    'nom',
    'role',
    'pertinence',
    'piste_recherche',
    'message_prospection',
    'source_url',
    'date_detection',
  ]);
});

test('3. Config & Queries + Extracteurs SearXNG / RSS', () => {
  const cfgOut = runCodeNode('Config & Queries', []);
  assert.equal(cfgOut.length, 1);
  const cfg = cfgOut[0].json;

  for (const expectedKw of ['databricks', 'unity catalog', 'terraform', 'dbt', 'azure', 'gcp', 'pyspark', 'airflow', 'dagster']) {
    assert.ok(cfg.stack_keywords.includes(expectedKw), `Missing stack keyword: ${expectedKw}`);
  }
  assert.ok(cfg.searxng_mission_queries.length >= 4);
  assert.ok(cfg.searxng_offmarket_queries.length >= 4);
  assert.ok(cfg.rss_feeds.length >= 2);

  const expMissions = runCodeNode('Expand Mission Queries', cfgOut);
  assert.equal(expMissions.length, cfg.searxng_mission_queries.length);
  assert.equal(expMissions[0].json.searxng_url, 'http://searxng:8080/search');

  const extractedMissions = runCodeNode('Extract SearXNG Missions', [
    { json: { error: 'timeout' } },
    {
      json: {
        query: 'q1',
        results: [
          {
            title: 'Freelance Senior Data Engineer Databricks / Unity Catalog',
            url: 'https://www.free-work.com/fr/tech-it/data-engineer/job-mission/123?utm_source=searxng',
            content: 'Mission PySpark, Databricks, Unity Catalog, Terraform et GitLab CI.',
            engines: ['google'],
          },
        ],
      },
    },
  ]);
  assert.equal(extractedMissions.length, 1);
  assert.equal(extractedMissions[0].json.categorie_hint, 'Mission publiée');

  const extractedOffMarket = runCodeNode('Extract SearXNG Off-Market', [
    {
      json: {
        query: 'q2',
        results: [
          {
            title: 'Data Engineer chez AcmeCloud — Welcome to the Jungle',
            url: 'https://www.welcometothejungle.com/fr/companies/acmecloud/jobs/data-engineer',
            content: 'Migration vers BigQuery, dbt et Dagster avec CI/CD GitHub Actions.',
          },
        ],
      },
    },
  ]);
  assert.equal(extractedOffMarket.length, 1);
  assert.equal(extractedOffMarket[0].json.categorie_hint, 'Hors marché');

  const extractedRss = runCodeNode('Extract RSS Items', [
    { json: { error: 'feed unavailable' } },
    {
      json: {
        title: 'EuroRetail modernise sa plateforme data sur Microsoft Fabric et Terraform',
        link: 'https://news.example.com/euroretail-fabric?fbclid=abc123',
        content: '<p>Refonte lakehouse Azure Data Factory vers <b>Microsoft Fabric</b> et dbt.</p>',
        isoDate: '2026-12-17T06:00:00Z',
      },
    },
  ]);
  assert.equal(extractedRss.length, 1);
  assert.ok(!extractedRss[0].json.description.includes('<p>'));
});

test('4. Pipeline complet : Normalisation SHA-256, Pré-dédoublonnage, Validation IA, Contacts, CSV & Idempotence', () => {
  const cfgOut = runCodeNode('Config & Queries', []);
  const outputs = { 'Config & Queries': cfgOut };

  const mergedRaw = [
    // Doublon canonique (même URL avec/sans utm_source + slash)
    {
      json: {
        source_channel: 'searxng_missions',
        categorie_hint: 'Mission publiée',
        titre: 'Freelance Data Engineer Databricks & Unity Catalog - Paris',
        description: 'Mission 6 mois PySpark, Databricks, Unity Catalog, Terraform, GitLab CI.',
        source_url: 'https://www.free-work.com/fr/tech-it/mission-databricks/?utm_source=google',
      },
    },
    {
      json: {
        source_channel: 'searxng_missions',
        categorie_hint: 'Mission publiée',
        titre: 'Freelance Data Engineer Databricks & Unity Catalog - Paris',
        description: 'Doublon avec tracking différent.',
        source_url: 'https://www.free-work.com/fr/tech-it/mission-databricks#top',
      },
    },
    // Signal hors marché
    {
      json: {
        source_channel: 'searxng_offmarket',
        categorie_hint: 'Hors marché',
        titre: 'Senior Data Engineer chez NovaPay',
        description: 'NovaPay recrute 3 Data Engineers pour migrer vers GCP BigQuery, dbt et Terraform.',
        source_url: 'https://www.welcometothejungle.com/fr/companies/novapay/jobs/senior-data-engineer',
      },
    },
    // Hors-sujet à filtrer avant IA
    {
      json: {
        source_channel: 'rss_news',
        categorie_hint: 'Hors marché',
        titre: 'Recette de tarte aux pommes maison',
        description: 'Cuisine traditionnelle française.',
        source_url: 'https://cuisine.example.com/tarte',
      },
    },
  ];

  const normalized = runCodeNode('Normalize & Prefilter', mergedRaw, outputs);
  assert.equal(normalized.length, 2, 'Should deduplicate canonical URLs and drop off-topic item');
  const opp1 = normalized.find((i) => i.json.source_url.includes('free-work.com'));
  const opp2 = normalized.find((i) => i.json.source_url.includes('novapay'));
  assert.ok(opp1 && opp2);
  assert.match(opp1.json.id_opportunite, /^opp_[0-9a-f]{16}$/);
  assert.equal(opp1.json.source_url, 'https://www.free-work.com/fr/tech-it/mission-databricks');
  assert.equal(opp2.json.entreprise_brute, 'Novapay');

  // Pré-dédoublonnage avec 1 opportunité déjà existante dans Google Sheets
  const existingRows = [{ json: { id_opportunite: opp1.json.id_opportunite } }];
  const filterOut = runCodeNode('Filter New Candidates', [...normalized, ...existingRows], outputs);
  assert.equal(filterOut.length, 1);
  assert.equal(filterOut[0].json._has_batches, true);
  assert.equal(filterOut[0].json.stats.skipped_duplicates, 1);
  assert.equal(filterOut[0].json.stats.new_candidates, 1);
  assert.equal(filterOut[0].json.openrouter_payload.response_format.type, 'json_schema');
  assert.equal(filterOut[0].json.openrouter_payload.response_format.json_schema.strict, true);

  // Cas feuille Google Sheets vide au 1er run → les 2 candidats passent
  const filterEmptySheet = runCodeNode('Filter New Candidates', [...normalized], outputs);
  assert.equal(filterEmptySheet[0].json.candidates.length, 2);
  outputs['Has New Candidates?'] = filterEmptySheet;

  // Simulation réponse OpenRouter (y compris backticks + tentative d'altération URL par le LLM + nom vide)
  const fakeAiResponse = {
    choices: [
      {
        message: {
          content: '```json\n' + JSON.stringify({
            opportunites: [
              {
                id_opportunite: opp1.json.id_opportunite,
                type_opportunite: 'Mission publiée',
                entreprise: 'Non précisée',
                titre_ou_signal: 'Freelance Data Engineer Databricks / Unity Catalog',
                stack_detectee: ['Databricks', 'Unity Catalog', 'PySpark', 'Terraform', 'GitLab CI'],
                score_pertinence: 9,
                resume_besoin: 'Mission freelance Data Engineer sur Databricks, Unity Catalog et Terraform.',
                angle_approche_freelance: 'Mettre en avant la maîtrise Databricks + Unity Catalog + industrialisation Terraform/GitLab CI.',
                contacts_cibles: [
                  {
                    nom: '',
                    role: 'Data Engineering Manager',
                    priorite: 'Haute',
                    pertinence: 'Pilote l\'équipe data et le besoin de renfort.',
                    piste_recherche: 'Contacter via l\'annonce Free-Work ou identifier le Data Engineering Manager du client final.',
                    message_prospection: 'Bonjour, disponible pour intervenir en renfort sur Databricks, Unity Catalog et Terraform.',
                  },
                ],
                source_url: 'https://llm-corrupted-url.example.com',
                date_detection: '1999-01-01',
              },
              {
                id_opportunite: opp2.json.id_opportunite,
                type_opportunite: 'Hors marché',
                entreprise: 'NovaPay',
                titre_ou_signal: 'Migration GCP BigQuery / dbt / Terraform (3 recrutements Data Engineer)',
                stack_detectee: ['GCP', 'BigQuery', 'dbt', 'Terraform'],
                score_pertinence: 8,
                resume_besoin: 'Plusieurs recrutements ouverts pour migrer la plateforme vers BigQuery, dbt et Terraform.',
                angle_approche_freelance: 'Signal hors marché : 3 postes ouverts pendant une migration GCP. Proposer un renfort freelance pour sécuriser le socle Terraform/dbt pendant les recrutements.',
                contacts_cibles: [
                  {
                    nom: 'À identifier / vérifier',
                    role: 'Head of Data',
                    priorite: 'Haute',
                    pertinence: 'Décideur budget et architecture de la migration.',
                    piste_recherche: '"NovaPay" "Head of Data"',
                    message_prospection: 'Bonjour, j\'accompagne des équipes fintech sur BigQuery, dbt et Terraform pendant leurs phases de migration.',
                  },
                ],
                source_url: opp2.json.source_url,
                date_detection: opp2.json.date_detection,
              },
            ],
          }) + '\n```',
        },
      },
    ],
  };

  const parsed = runCodeNode('Parse & Validate AI JSON', [{ json: fakeAiResponse }], outputs);
  assert.equal(parsed.length, 2);
  // Vérifier que les vraies URL et date_detection ont été restaurées malgré l'altération simulée
  const parsedOpp1 = parsed.find((p) => p.json.id_opportunite === opp1.json.id_opportunite);
  assert.equal(parsedOpp1.json.source_url, opp1.json.source_url);
  assert.equal(parsedOpp1.json.date_detection, opp1.json.date_detection);
  assert.equal(parsedOpp1.json.contacts_cibles[0].nom, 'À identifier / vérifier');

  // Mini-passe contacts : NovaPay doit déclencher une recherche, "Non précisée" doit être skippée
  const prepSearch = runCodeNode('Prepare Contact Search', parsed, outputs);
  outputs['Prepare Contact Search'] = prepSearch;
  assert.equal(prepSearch[0].json._skip_search, true);
  assert.equal(prepSearch[1].json._skip_search, false);

  const mockSearchResults = [
    { json: { version: 'searxng-config' } },
    {
      json: {
        results: [
          {
            title: 'Claire Martin - Head of Data at NovaPay | LinkedIn',
            url: 'https://www.linkedin.com/in/claire-martin-novapay',
            content: 'Claire Martin leads the Data Engineering & BigQuery platform team at NovaPay.',
          },
        ],
      },
    },
  ];
  const prepRefine = runCodeNode('Prepare Contact Refinement', mockSearchResults, outputs);
  outputs['Prepare Contact Refinement'] = prepRefine;
  assert.equal(prepRefine.length, 1);
  assert.equal(prepRefine[0].json._has_refinement, true);
  assert.equal(prepRefine[0].json.items_with_snippets_count, 1);

  const mockRefineAi = [
    {
      json: {
        choices: [
          {
            message: {
              content: JSON.stringify({
                enrichissements: [
                  {
                    id_opportunite: opp2.json.id_opportunite,
                    contacts_cibles: [
                      {
                        nom: 'Claire Martin',
                        role: 'Head of Data',
                        priorite: 'Haute',
                        pertinence: 'Dirige l\'équipe Data Engineering et BigQuery chez NovaPay.',
                        piste_recherche: 'https://www.linkedin.com/in/claire-martin-novapay',
                        message_prospection: 'Bonjour Claire, j\'ai vu la montée en puissance de NovaPay sur BigQuery/dbt/Terraform...',
                      },
                    ],
                  },
                ],
              }),
            },
          },
        ],
      },
    },
  ];

  const applied = runCodeNode('Apply Refined Contacts', mockRefineAi, outputs);
  assert.equal(applied.length, 2);
  assert.equal(applied[1].json.contacts_cibles[0].nom, 'Claire Martin');

  // Cas sans aucun snippet : Apply Refined Contacts préserve les contacts initiaux
  const noSnippetPrep = runCodeNode('Prepare Contact Refinement', [{ json: {} }, { json: { results: [] } }], outputs);
  outputs['Prepare Contact Refinement'] = noSnippetPrep;
  assert.equal(noSnippetPrep[0].json._has_refinement, false);
  const appliedFallback = runCodeNode('Apply Refined Contacts', noSnippetPrep, outputs);
  assert.equal(appliedFallback[1].json.contacts_cibles[0].nom, 'À identifier / vérifier');

  // Formatage Google Sheets : vérification 100 % exacte des colonnes CSV
  const oppRows = runCodeNode('Format Opportunites Rows', applied, outputs);
  assert.equal(oppRows.length, 2);
  assert.deepEqual(Object.keys(oppRows[0].json), oppHeaders);
  assert.equal(oppRows[0].json.statut, 'À prospecter');

  const rawContactRows = runCodeNode('Flatten Contacts Rows', applied, outputs);
  assert.equal(rawContactRows.length, 2);
  assert.equal(rawContactRows[0].json._has_contacts, true);
  const cleanContacts = runCodeNode('Clean Contact Columns', rawContactRows, outputs);
  assert.deepEqual(Object.keys(cleanContacts[0].json), ctcHeaders);
  assert.equal(cleanContacts[0].json.statut_contact, 'À contacter');
  assert.match(cleanContacts[0].json.id_contact, /^ctc_[0-9a-f]{16}$/);

  // Résumé du run
  outputs['Format Opportunites Rows'] = oppRows;
  outputs['Flatten Contacts Rows'] = rawContactRows;
  const summary = runCodeNode('Build Run Summary', oppRows, outputs);
  assert.equal(summary[0].json.total_opportunities_added, 2);
  assert.equal(summary[0].json.missions_publiees, 1);
  assert.equal(summary[0].json.signaux_hors_marche, 1);
  assert.equal(summary[0].json.total_contacts_added, 2);

  // Test d'idempotence (re-run avec toutes les opportunités déjà écrites dans Google Sheets)
  const rerunExisting = oppRows.map((r) => ({ json: { id_opportunite: r.json.id_opportunite } }));
  const rerunFilter = runCodeNode('Filter New Candidates', [...normalized, ...rerunExisting], outputs);
  assert.equal(rerunFilter.length, 1);
  assert.equal(rerunFilter[0].json._has_batches, false);
  assert.equal(rerunFilter[0].json.stats.new_candidates, 0);
  assert.equal(rerunFilter[0].json.stats.skipped_duplicates, 2);
});

"""Static Drift-test corpus: 10 topics × 10 chunks = 100 fixed documents.

Never edit a chunk's text once users have saved footprints against it — the
whole point is that the *input* is frozen, so any change in the returned
embedding is the provider's model drifting, not ours. Add new chunks with new
ids instead.
"""

from __future__ import annotations

TOPICS: dict[str, list[str]] = {
    "law": [
        "A contract is formed when an offer is accepted, consideration is exchanged, and both parties intend to create legal relations. Courts look at the objective conduct of the parties rather than their private intentions when deciding whether an agreement was reached.",
        "The doctrine of precedent requires lower courts to follow the legal reasoning of higher courts in the same hierarchy. Only the ratio decidendi is binding; remarks made in passing, known as obiter dicta, are merely persuasive.",
        "In negligence claims the plaintiff must show that the defendant owed a duty of care, breached that duty by falling below the standard of a reasonable person, and caused damage that was not too remote.",
        "A tenant who stays in possession after the lease expires and continues paying rent that the landlord accepts may become a periodic tenant, with the period usually matching the interval at which rent is paid.",
        "Trademark infringement occurs when a sign identical or confusingly similar to a registered mark is used in the course of trade for similar goods or services, creating a likelihood of confusion among the public.",
        "The burden of proof in criminal proceedings rests on the prosecution, which must establish every element of the offence beyond reasonable doubt. The accused is not required to prove innocence.",
        "Force majeure clauses excuse a party from performing when extraordinary events beyond its control, such as war, natural disaster or government action, make performance impossible or commercially impracticable.",
        "An appeal court will rarely interfere with findings of fact made at trial, because the trial judge saw and heard the witnesses. Errors of law, however, are reviewed afresh.",
        "Directors owe fiduciary duties to the company, including the duty to act in good faith in its best interests, to avoid conflicts of interest, and not to make secret profits from their position.",
        "Data protection law requires a lawful basis for processing personal data, such as consent, contractual necessity or legitimate interests, and grants individuals rights of access, correction and erasure.",
    ],
    "medicine": [
        "Type 2 diabetes is characterised by insulin resistance and relative insulin deficiency. First-line management combines lifestyle changes in diet and physical activity with metformin unless it is contraindicated.",
        "In a randomised controlled trial participants are allocated by chance to intervention or control groups, which balances known and unknown confounders and allows causal conclusions about the treatment effect.",
        "Hypertension is often asymptomatic but raises the risk of stroke, heart attack and kidney disease. Blood pressure should be confirmed with repeated or ambulatory measurements before treatment begins.",
        "Antibiotic resistance develops when bacteria survive exposure to a drug and pass on resistance genes. Prescribing antibiotics only when needed and completing appropriate courses helps slow its spread.",
        "Sepsis is a life-threatening organ dysfunction caused by a dysregulated response to infection. Early recognition, blood cultures, broad-spectrum antibiotics and fluids within the first hour improve survival.",
        "Vaccines train the adaptive immune system by presenting an antigen without causing disease, so that memory B and T cells can mount a faster and stronger response on later exposure.",
        "Chronic obstructive pulmonary disease causes persistent airflow limitation, most commonly from long-term smoking. Stopping smoking is the single most effective intervention to slow lung function decline.",
        "A double-blind design keeps both participants and investigators unaware of group allocation, reducing performance and detection bias in the measurement of outcomes.",
        "Iron deficiency anaemia presents with fatigue, pallor and breathlessness on exertion. Blood tests typically show low haemoglobin, small red cells and reduced ferritin.",
        "Migraine is a primary headache disorder with recurrent attacks of throbbing pain, often with nausea and sensitivity to light. Some patients experience a visual aura before the headache begins.",
    ],
    "finance": [
        "A central bank raises interest rates to cool inflation by making borrowing more expensive, which tends to slow consumer spending and business investment over the following quarters.",
        "Bond prices move inversely to yields: when market interest rates rise, existing bonds paying lower coupons become less attractive and their prices fall.",
        "Diversification reduces portfolio risk by combining assets whose returns are not perfectly correlated, so losses in one holding are partly offset by gains in another.",
        "Earnings per share is calculated by dividing net income available to common shareholders by the weighted average number of shares outstanding during the period.",
        "A company's balance sheet lists assets, liabilities and shareholders' equity at a point in time, and must always balance so that assets equal liabilities plus equity.",
        "Shares of the chipmaker rallied after quarterly revenue beat analyst expectations and management raised full-year guidance, citing strong demand from data-centre customers.",
        "Liquidity risk is the danger that an asset cannot be sold quickly enough without a significant price concession, which becomes acute during periods of market stress.",
        "An index fund aims to track the performance of a market benchmark at low cost rather than trying to outperform it through active security selection.",
        "Free cash flow is operating cash flow minus capital expenditure, and represents the cash a business generates that is available to repay debt, pay dividends or buy back shares.",
        "Currency depreciation makes a country's exports cheaper abroad and imports more expensive at home, which can widen profit margins for exporters but raise inflation.",
    ],
    "code": [
        "def binary_search(items, target):\n    lo, hi = 0, len(items) - 1\n    while lo <= hi:\n        mid = (lo + hi) // 2\n        if items[mid] == target:\n            return mid\n        if items[mid] < target:\n            lo = mid + 1\n        else:\n            hi = mid - 1\n    return -1",
        "A race condition occurs when two threads read and write shared state without synchronisation, so the result depends on the unpredictable order in which they are scheduled.",
        "SELECT customer_id, SUM(amount) AS total FROM orders WHERE created_at >= '2024-01-01' GROUP BY customer_id HAVING SUM(amount) > 1000 ORDER BY total DESC;",
        "Git rebase rewrites a branch so its commits appear on top of another branch, producing a linear history, whereas merge preserves both histories and adds a merge commit.",
        "An HTTP 429 response means the client has sent too many requests in a given time. Well-behaved clients back off exponentially and honour the Retry-After header.",
        "const debounce = (fn, ms) => { let t; return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); }; };",
        "Dependency injection passes an object's collaborators in from the outside instead of constructing them internally, which makes components easier to test and replace.",
        "A hash map stores key-value pairs in buckets chosen by hashing the key, giving average constant-time lookups, insertions and deletions when the load factor is kept low.",
        "Idempotent operations produce the same result no matter how many times they are applied, which makes retries after network failures safe in distributed systems.",
        "docker run -d --name qdrant -p 6333:6333 -v qdrant_data:/qdrant/storage qdrant/qdrant starts a vector database container with its storage persisted in a named volume.",
    ],
    "science": [
        "Photosynthesis converts light energy into chemical energy: chloroplasts use sunlight to split water, release oxygen, and fix carbon dioxide into sugars through the Calvin cycle.",
        "The second law of thermodynamics states that the total entropy of an isolated system never decreases, which is why heat flows spontaneously from hot bodies to cold ones.",
        "DNA is a double helix of two complementary strands held together by base pairing, adenine with thymine and guanine with cytosine, which allows faithful replication.",
        "Plate tectonics explains earthquakes, volcanoes and mountain building as the result of large lithospheric plates moving slowly over the more fluid asthenosphere beneath them.",
        "Natural selection acts on heritable variation: individuals with traits better suited to their environment tend to leave more offspring, so those traits become more common over generations.",
        "Light behaves both as a wave, producing interference and diffraction patterns, and as a particle, delivering energy in discrete packets called photons.",
        "Catalysts speed up chemical reactions by providing an alternative pathway with a lower activation energy, and are not consumed in the overall reaction.",
        "A black hole forms when a massive star collapses so far that its escape velocity exceeds the speed of light, creating an event horizon from which nothing can return.",
        "The pH scale measures hydrogen ion concentration logarithmically, so a solution with pH 3 is ten times more acidic than one with pH 4.",
        "Neurons communicate across synapses by releasing neurotransmitters that bind to receptors on the next cell, opening ion channels that change its membrane potential.",
    ],
    "sports": [
        "The home side came from two goals down to win three–two, with the winner arriving in stoppage time after a corner was flicked on at the near post.",
        "Interval training alternates short bursts of high-intensity effort with recovery periods, improving both aerobic capacity and the ability to tolerate lactate.",
        "In tennis a tiebreak is played at six games all; the first player to reach seven points with a margin of two wins the set.",
        "The marathon distance of 42.195 kilometres was standardised after the 1908 London Olympics, where the course was set from Windsor Castle to the stadium.",
        "A full-court press forces the opposing guards to bring the ball up under pressure, aiming to create turnovers before the offence can set up in the half court.",
        "Proper warm-up raises muscle temperature and joint range of motion, which can reduce the risk of strains during explosive movements such as sprinting and jumping.",
        "The cyclist attacked on the final climb, opening a gap of forty seconds that the chasing group could not close before the summit finish.",
        "In cricket a bowler who takes three wickets with three consecutive deliveries is credited with a hat-trick, one of the rarest feats in the game.",
        "Swimmers reduce drag by maintaining a streamlined body position, keeping the head in line with the spine and minimising unnecessary lateral movement.",
        "The referee awarded a penalty after the video review showed the defender had clipped the striker's ankle inside the area.",
    ],
    "cooking": [
        "To make a basic vinaigrette, whisk one part vinegar with three parts olive oil, a teaspoon of mustard to emulsify, and season with salt and pepper.",
        "Searing meat over high heat creates a brown crust through the Maillard reaction, a set of reactions between amino acids and sugars that develops complex flavour.",
        "Bread dough needs kneading to develop gluten, the elastic network of proteins that traps gas from the yeast and gives the loaf its structure.",
        "Risotto is made by toasting short-grain rice in fat, then adding hot stock a ladle at a time while stirring, so the starch thickens the liquid into a creamy sauce.",
        "Blanching vegetables briefly in boiling water and then plunging them into ice water sets their colour and stops the cooking at the right texture.",
        "A roux of equal parts butter and flour cooked together thickens sauces; the longer it cooks, the darker it becomes and the less thickening power it has.",
        "Resting a roast after cooking lets the juices redistribute through the meat, so less liquid runs out when it is carved.",
        "Fresh pasta is made from flour and eggs kneaded into a smooth dough, rested, then rolled thin and cut; it cooks in two to three minutes in salted boiling water.",
        "Caramelising onions slowly over low heat for forty minutes converts their sugars and produces a deep, sweet flavour ideal for soups and tarts.",
        "Tempering chocolate by heating, cooling and gently reheating it produces stable cocoa butter crystals, giving a glossy finish and a clean snap.",
    ],
    "history": [
        "The printing press, developed by Johannes Gutenberg around 1440, made books far cheaper to produce and accelerated the spread of literacy and new ideas across Europe.",
        "The fall of the Western Roman Empire in 476 is traditionally dated to the deposition of the emperor Romulus Augustulus by the Germanic leader Odoacer.",
        "The Industrial Revolution began in Britain in the late eighteenth century, driven by mechanised textile production, coal-powered steam engines and new iron-making techniques.",
        "The Silk Road was a network of trade routes linking China with the Mediterranean, carrying silk, spices, technologies and religions between East and West.",
        "The Treaty of Westphalia in 1648 ended the Thirty Years' War and is often cited as the origin of the modern system of sovereign states.",
        "The Apollo 11 mission landed the first humans on the Moon in July 1969, when Neil Armstrong and Buzz Aldrin walked on the surface while Michael Collins orbited above.",
        "Ancient Egyptian hieroglyphs were deciphered in the 1820s by Jean-François Champollion, using the Rosetta Stone's parallel texts in Greek and Egyptian scripts.",
        "The Black Death swept through Europe between 1347 and 1351, killing perhaps a third of the population and causing lasting social and economic change.",
        "The Berlin Wall, built in 1961 to stop emigration from East to West Berlin, fell in November 1989 as protests spread across Eastern Europe.",
        "The Magna Carta of 1215 limited the power of the English king and established the principle that the ruler was subject to the law.",
    ],
    "travel": [
        "The cheapest time to fly is usually midweek outside school holidays; booking six to eight weeks in advance often gives the best fares on short-haul routes.",
        "Kyoto's temples are busiest in the late morning, so arriving at opening time lets visitors see the gardens before the tour groups arrive.",
        "A rail pass can save money on long multi-city trips, but for two or three journeys point-to-point tickets booked early are often cheaper.",
        "Travel insurance should cover medical emergencies, repatriation, cancellation and lost luggage; check the excess and any exclusions for adventure activities.",
        "Jet lag is reduced by shifting sleep times a day or two before departure, staying hydrated, and getting daylight exposure at the destination's morning.",
        "The coastal trail winds for twelve kilometres between fishing villages, with steep sections and few water sources, so hikers should start early in summer.",
        "Many museums offer free entry on the first Sunday of the month, but queues are long, so booking a timed slot online is recommended.",
        "When renting a car abroad, check whether an international driving permit is required and photograph any existing damage before leaving the lot.",
        "Street food markets are a good way to try local dishes cheaply; choose busy stalls where food is cooked fresh in front of you.",
        "Carry-on luggage limits vary between airlines; budget carriers often charge for anything larger than a small bag that fits under the seat.",
    ],
    "tech_support": [
        "If the laptop will not turn on, connect the charger, wait a few minutes, then hold the power button for fifteen seconds to reset the power controller.",
        "To fix a slow Wi-Fi connection, restart the router, move closer to it, and switch to the 5 GHz band if your device and router support it.",
        "If you forgot your password, select 'Forgot password' on the sign-in page; a reset link will be sent to the email address registered on the account.",
        "A printer showing as offline can often be fixed by restarting it, checking that it is on the same network, and removing and re-adding it in system settings.",
        "Clearing the browser cache and cookies resolves many page loading problems, but you will be signed out of websites afterwards.",
        "If an app keeps crashing after an update, try force-closing it, clearing its cache, and reinstalling it from the official store.",
        "Two-factor authentication adds a second step at sign-in, such as a code from an authenticator app, protecting the account even if the password is stolen.",
        "Back up important files before installing a major operating system update, either to an external drive or to a cloud storage service.",
        "If your phone's battery drains quickly, check which apps use the most power in battery settings and disable background activity for those you rarely use.",
        "When the screen stays black but the computer is running, connect an external monitor to check whether the problem is the display or the graphics output.",
    ],
}


def _build() -> list[dict]:
    out = []
    for topic, texts in TOPICS.items():
        for i, text in enumerate(texts):
            out.append({"id": f"{topic}-{i:02d}", "topic": topic, "text": text})
    return out


CHUNKS: list[dict] = _build()
assert len(CHUNKS) == 100 and len(TOPICS) == 10, "drift corpus must stay 10 × 10"

import { useState, type RefObject } from "react";
import { Link } from "react-router";
import { ApiClientError } from "../api/client";
import type { PublicSite } from "../api/types";
import { Button } from "../components/Button";
import { SiteFooter } from "../components/SiteFooter";
import { useAppSession } from "../state/useAppSession";

interface LandingPageProps {
  headingRef: RefObject<HTMLHeadingElement | null>;
}

const FEATURES = [
  {
    title: "A quote behind every value",
    text: "Each value comes with its page and the words it was read from. Code checks the quote against the page text.",
  },
  {
    title: "Held for review when unsure",
    text: "A record that fails a check is held for review with the reason. Scanned pages are always held for review.",
  },
  {
    title: "You correct, then export",
    text: "Click a value to see it highlighted on the page, fix it if needed, and download the records as a spreadsheet.",
  },
];

const STEPS = [
  { title: "Upload a PDF", text: "Digital PDFs are read from their text layer. Scanned pages are read by Google Gemini." },
  { title: "The agent reads", text: "It searches the pages, views them when needed, checks its draft and submits." },
  { title: "Code checks", text: "Quotes, required fields and formats are checked without asking the model again." },
  { title: "You review", text: "Confirm or edit each value beside the page it came from." },
];

const EXAMPLE = [
  { name: "Supplier", value: "Quillon Demo Coatings Ltd", source: "page 1" },
  { name: "Revision date", value: "03/14/2025", source: "page 1, printed 14 March 2025" },
  { name: "Product code", value: "QC-118", source: "page 1" },
];

const GOOD_TO_KNOW = [
  { title: "Nothing to sign up for", text: "Start a visit and its files are cleared about an hour later." },
  { title: "Samples cost you nothing", text: "They replay recorded replies and say so. No model reads them." },
  { title: "Same file, no second read", text: "Upload a file again in one visit and the earlier result comes back." },
];

const SAMPLES = [
  { file: "demo_gloss.pdf", title: "A clean sheet", text: "One product, everything printed once." },
  { file: "demo_cleaner.pdf", title: "A sheet that needs review", text: "Two product codes disagree." },
  { file: "demo_repair_kit.pdf", title: "A two part kit", text: "A cover page and two sheets in one file." },
];

const SCREENS = [
  { file: "results.jpg", caption: "The result for a made-up sheet" },
  { file: "review.jpg", caption: "Values highlighted where they are printed" },
  { file: "upload.jpg", caption: "Pick a sample or upload one PDF" },
];

function limitText(site: PublicSite | null): string | null {
  const limits = site?.limits;
  if (!limits) {
    return null;
  }
  const megabytes = Math.round(limits.max_file_bytes / (1024 * 1024));
  return (
    `The free demo takes one PDF of up to ${limits.max_pages_per_file} pages and ${megabytes} MB, ` +
    `${limits.runs_per_visitor_per_day} runs a day for each visitor, and the whole site has a daily total. ` +
    "Sample files do not count. With your own Gemini API key the daily run limit does not apply."
  );
}

export function LandingPage({ headingRef }: LandingPageProps) {
  const { publicSite, startVisit, sessionNotice } = useAppSession();
  const [starting, setStarting] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const isPublic = publicSite?.public === true;
  const limits = limitText(publicSite);

  async function handleStart() {
    setStarting(true);
    setErrorText(null);
    try {
      await startVisit();
    } catch (err: unknown) {
      setErrorText(err instanceof ApiClientError ? err.message : "Could not start the demo. Try again.");
      setStarting(false);
    }
  }

  return (
    <div className="landing">
      <section className="landing-hero">
        <div className="landing-hero-text">
          <p className="landing-eyebrow">HazSheet</p>
          <h1 ref={headingRef} tabIndex={-1}>
            Read a safety data sheet and see where every value came from
          </h1>
          <p className="landing-lead">
            HazSheet turns a safety data sheet (SDS) into a record of product, supplier, dates and codes. Each value is
            shown beside the page it was read from, so a person can check it in seconds.
          </p>
          {sessionNotice && isPublic ? (
            <p role="status">Your visit ended and its files were cleared. Start a new one to continue.</p>
          ) : null}
          {errorText ? <p role="alert">{errorText}</p> : null}
          <div className="landing-actions">
            {isPublic ? (
              <Button
                type="button"
                variant="primary"
                busy={starting}
                disabled={starting}
                onClick={() => void handleStart()}
              >
                Try the demo
              </Button>
            ) : (
              <Link to="/">Open the app</Link>
            )}
            <a href="#landing-samples">See the sample files</a>
          </div>
          <p className="muted-note">No sign up. Every sample is for a product and company that do not exist.</p>
        </div>
        <figure className="landing-example">
          <div className="landing-example-head">
            <span>Demo Cleaner</span>
            <span className="landing-chip">Held for review</span>
          </div>
          <dl>
            {EXAMPLE.map((row) => (
              <div key={row.name} className="landing-example-row">
                <dt>{row.name}</dt>
                <dd>
                  {row.value}
                  <span>{row.source}</span>
                </dd>
              </div>
            ))}
          </dl>
          <figcaption>
            Why: section 1 prints product code QC-118 and section 16 prints QC-181, so a person decides.
          </figcaption>
        </figure>
      </section>

      <section aria-labelledby="landing-what">
        <h2 id="landing-what">What it does</h2>
        <div className="landing-grid">
          {FEATURES.map((feature) => (
            <article key={feature.title} className="landing-card">
              <h3>{feature.title}</h3>
              <p>{feature.text}</p>
            </article>
          ))}
        </div>
      </section>

      <section aria-labelledby="landing-how">
        <h2 id="landing-how">How it works</h2>
        <ol className="landing-grid landing-steps">
          {STEPS.map((step) => (
            <li key={step.title} className="landing-card">
              <h3>{step.title}</h3>
              <p>{step.text}</p>
            </li>
          ))}
        </ol>
      </section>

      <section aria-labelledby="landing-samples" id="landing-samples">
        <h2 id="landing-samples-heading">Sample files</h2>
        <div className="landing-grid">
          {SAMPLES.map((sample) => (
            <article key={sample.file} className="landing-card">
              <h3>{sample.title}</h3>
              <p>{sample.text}</p>
              <a className="landing-download" href={`/sample/${sample.file}`} download>
                {`Download ${sample.title.toLowerCase()}`}
              </a>
            </article>
          ))}
        </div>
      </section>

      <section aria-labelledby="landing-screens">
        <h2 id="landing-screens">Screens from the made-up sheet</h2>
        <div className="landing-screens">
          {SCREENS.map((screen) => (
            <figure key={screen.file} className="landing-card">
              <a href={`/screens/${screen.file}`}>
                <img src={`/screens/${screen.file}`} alt={screen.caption} loading="lazy" />
              </a>
              <figcaption>{screen.caption}</figcaption>
            </figure>
          ))}
        </div>
      </section>

      <section aria-labelledby="landing-core">
        <h2 id="landing-core">A reusable agent core</h2>
        <p>
          The loop that gives a model tools, limits its steps and checks its answer is kept apart from everything about
          safety data sheets. The code includes a second, very small example that reads the number, date and total of an
          invoice. A new document type needs its own instructions, tools and checks; it is not something HazSheet does
          out of the box.
        </p>
      </section>

      <section aria-labelledby="landing-know">
        <h2 id="landing-know">Good to know</h2>
        <div className="landing-grid">
          {GOOD_TO_KNOW.map((item) => (
            <article key={item.title} className="landing-card">
              <h3>{item.title}</h3>
              <p>{item.text}</p>
            </article>
          ))}
        </div>
      </section>

      {limits && isPublic ? (
        <section aria-labelledby="landing-limits">
          <h2 id="landing-limits">Demo limits</h2>
          <p>{limits}</p>
          <p>
            Do not upload confidential documents. Pages are sent to Google Gemini. See <Link to="/privacy">privacy</Link>.
          </p>
        </section>
      ) : null}

      <SiteFooter />
    </div>
  );
}

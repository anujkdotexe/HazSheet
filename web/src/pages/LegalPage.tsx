import type { RefObject } from "react";
import { Link } from "react-router";
import { SiteFooter } from "../components/SiteFooter";

export type LegalKind = "privacy" | "terms" | "licence";

interface LegalPageProps {
  kind: LegalKind;
  headingRef: RefObject<HTMLHeadingElement | null>;
}

interface Part {
  heading: string;
  text: string[];
}

export const LEGAL_PAGES: Record<LegalKind, { title: string; parts: Part[] }> = {
  privacy: {
    title: "Privacy",
    parts: [
      {
        heading: "What the demo keeps",
        text: [
          "You do not create an account. Starting the demo makes a temporary visitor session, held by one cookie that is used only to keep you signed in to that session.",
          "Your uploaded file, the records read from it and your exports are stored on the server or its database. A visit ends about an hour after it starts, and its data is then deleted at the next clean up, at the latest within a day. You can clear it sooner with Delete my data in Settings.",
          "The hosted site runs on Vercel, with visit data in a Neon Postgres database and usage counts in Upstash Redis.",
          "Usage counts and the total cost of model calls are kept after that. A short activity record (visitor number, time and action) may also be kept. None of these contain your file.",
        ],
      },
      {
        heading: "What is sent to Google",
        text: [
          "To read a document, HazSheet sends its text to Google Gemini. For scanned pages, and when a check needs it, it sends page images. Google handles that data under its own terms for the API key in use, which is either the site's or yours.",
          "Do not upload confidential documents or documents with personal information.",
        ],
      },
      {
        heading: "Your own API key",
        text: [
          "If you enter your own Gemini API key, it is sent to this server with your run request and used from memory for that run. It is not saved, written to logs or shown again. Reload the page and it is gone.",
        ],
      },
      {
        heading: "Network addresses",
        text: [
          "Your network address is used to apply daily limits and is stored only as a scrambled value that changes each day. The hosting provider keeps its own request logs, which include network addresses.",
          "There is no advertising and there are no tracking or analytics scripts.",
        ],
      },
    ],
  },
  terms: {
    title: "Terms of use",
    parts: [
      {
        heading: "A demonstration",
        text: [
          "HazSheet is a personal project shown so that it can be tried and evaluated. It may change, stop or be withdrawn at any time.",
        ],
      },
      {
        heading: "Check every result",
        text: [
          "Values read by a model can be wrong or missing. Check them against the original safety data sheet. Do not rely on HazSheet for any safety, legal or compliance decision.",
        ],
      },
      {
        heading: "Fair use",
        text: [
          "Upload only files you have the right to use. Do not upload confidential or personal information, try to get around the limits, or disrupt the service.",
        ],
      },
      {
        heading: "No warranty",
        text: [
          "The service is provided as is, without warranty of any kind. As far as the law allows, the author is not liable for loss arising from its use.",
        ],
      },
    ],
  },
  licence: {
    title: "Licence",
    parts: [
      {
        heading: "All Rights Reserved",
        text: [
          "Copyright (c) 2027 Anuj Kondawar. All Rights Reserved.",
          "The code is published so that it can be read and evaluated. No licence is granted to use, copy, modify, merge, publish, distribute, sublicense or sell any part of it without prior written permission from Anuj Kondawar.",
          "The software is provided as is, without warranty of any kind.",
        ],
      },
      {
        heading: "Third party parts",
        text: [
          "Third party components keep their own licences, including the fonts (SIL Open Font License 1.1) and the software packages the app depends on.",
        ],
      },
    ],
  },
};

export function LegalPage({ kind, headingRef }: LegalPageProps) {
  const page = LEGAL_PAGES[kind];
  return (
    <div className="landing legal">
      <p>
        <Link to="/about">Back to HazSheet</Link>
      </p>
      <h1 ref={headingRef} tabIndex={-1}>
        {page.title}
      </h1>
      {page.parts.map((part) => (
        <section key={part.heading}>
          <h2>{part.heading}</h2>
          {part.text.map((paragraph) => (
            <p key={paragraph}>{paragraph}</p>
          ))}
        </section>
      ))}
      <SiteFooter />
    </div>
  );
}

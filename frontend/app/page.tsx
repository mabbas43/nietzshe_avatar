import { AgentWidget } from "@/components/AgentWidget";
import { OpenAgentButton } from "@/components/OpenAgentButton";

const SERVICES = [
  {
    title: "Agentic workflow automation",
    body: "AI agents that take over the slow, manual steps in your operations: reading documents, updating systems, chasing follow-ups.",
  },
  {
    title: "LLM applications",
    body: "Assistants, copilots and search over your own data, built on hosted models with the guardrails a business needs.",
  },
  {
    title: "Full-stack AI web apps",
    body: "Production web apps with AI at the core, from the first prototype to a deployed, monitored product.",
  },
];

const STEPS = [
  {
    title: "Talk to the assistant",
    body: "Describe your project by chat in a few minutes: the problem, how you handle it today, what it must do.",
  },
  {
    title: "Muhammad reviews it",
    body: "Your requirements arrive as a structured brief, so the follow-up starts from what you already said.",
  },
  {
    title: "You get a reply by email",
    body: "Within 24 hours, with next steps and a proper estimate once the scope is clear.",
  },
];

export default function Home() {
  return (
    <main className="mx-auto max-w-5xl px-4 pb-32 sm:px-8">
      <nav className="flex items-center justify-between py-6">
        <span className="font-semibold tracking-tight">Muhammad Abbas</span>
        <span className="text-sm text-neutral-500 dark:text-neutral-400">
          AI Engineer
        </span>
      </nav>

      <section className="py-16 sm:py-24">
        <p className="mb-4 text-sm font-medium tracking-wide text-neutral-500 uppercase dark:text-neutral-400">
          AI engineer for hire
        </p>
        <h1 className="max-w-3xl text-4xl leading-tight font-semibold tracking-tight text-balance sm:text-5xl">
          I build AI systems that take real work off your team&apos;s plate.
        </h1>
        <p className="mt-6 max-w-2xl text-lg leading-relaxed text-neutral-600 dark:text-neutral-300">
          Have a project in mind? Tell my AI assistant about it. It asks the
          right questions, and I get back to you with a clear plan.
        </p>
        <div className="mt-10 flex flex-wrap items-center gap-4">
          <OpenAgentButton>
            Tell my assistant about your project
          </OpenAgentButton>
          <span className="text-sm text-neutral-500 dark:text-neutral-400">
            Takes about 5 minutes
          </span>
        </div>
      </section>

      <section aria-labelledby="services" className="py-12">
        <h2
          id="services"
          className="mb-8 text-2xl font-semibold tracking-tight"
        >
          What I build
        </h2>
        <div className="grid gap-4 sm:grid-cols-3">
          {SERVICES.map((s) => (
            <article
              key={s.title}
              className="rounded-2xl border border-neutral-200 p-6 dark:border-neutral-800"
            >
              <h3 className="font-semibold">{s.title}</h3>
              <p className="mt-2 text-sm leading-relaxed text-neutral-600 dark:text-neutral-300">
                {s.body}
              </p>
            </article>
          ))}
        </div>
      </section>

      <section aria-labelledby="how" className="py-12">
        <h2 id="how" className="mb-8 text-2xl font-semibold tracking-tight">
          How it works
        </h2>
        <ol className="grid gap-6 sm:grid-cols-3">
          {STEPS.map((s, i) => (
            <li key={s.title}>
              <span className="flex size-8 items-center justify-center rounded-full bg-neutral-100 text-sm font-semibold dark:bg-neutral-800">
                {i + 1}
              </span>
              <h3 className="mt-4 font-semibold">{s.title}</h3>
              <p className="mt-2 text-sm leading-relaxed text-neutral-600 dark:text-neutral-300">
                {s.body}
              </p>
            </li>
          ))}
        </ol>
      </section>

      <AgentWidget />
    </main>
  );
}

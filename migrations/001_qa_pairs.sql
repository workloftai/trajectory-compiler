-- Workloft trajectory-compiler: ACC-style QA pairs distilled from agent trajectories
-- Append-only, service role only. Mirrors the audit_log policy.

CREATE TABLE IF NOT EXISTS public.workloft_trajectory_qa_pairs (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  session_id      text NOT NULL,
  agent           text,
  turn_count      int NOT NULL,
  question        text NOT NULL,
  answer          text NOT NULL,
  supporting_turn_ids text[] NOT NULL DEFAULT '{}',
  qa_type         text CHECK (qa_type IN ('factoid', 'reasoning', 'composition', 'temporal', 'other')),
  source_model    text,
  cost_usd        numeric(12,6) DEFAULT 0,
  raw_extraction  jsonb,
  created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_trajqa_session ON public.workloft_trajectory_qa_pairs (session_id);
CREATE INDEX IF NOT EXISTS idx_trajqa_agent   ON public.workloft_trajectory_qa_pairs (agent);
CREATE INDEX IF NOT EXISTS idx_trajqa_type    ON public.workloft_trajectory_qa_pairs (qa_type);
CREATE INDEX IF NOT EXISTS idx_trajqa_created ON public.workloft_trajectory_qa_pairs (created_at DESC);

ALTER TABLE public.workloft_trajectory_qa_pairs ENABLE ROW LEVEL SECURITY;

-- Block UPDATE and DELETE. Service role inserts only.
CREATE OR REPLACE FUNCTION public.workloft_trajqa_block_mutation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'workloft_trajectory_qa_pairs is append-only';
END;
$$;

DROP TRIGGER IF EXISTS trg_trajqa_block_update ON public.workloft_trajectory_qa_pairs;
CREATE TRIGGER trg_trajqa_block_update BEFORE UPDATE ON public.workloft_trajectory_qa_pairs
  FOR EACH ROW EXECUTE FUNCTION public.workloft_trajqa_block_mutation();

DROP TRIGGER IF EXISTS trg_trajqa_block_delete ON public.workloft_trajectory_qa_pairs;
CREATE TRIGGER trg_trajqa_block_delete BEFORE DELETE ON public.workloft_trajectory_qa_pairs
  FOR EACH ROW EXECUTE FUNCTION public.workloft_trajqa_block_mutation();

-- Each member connects their own CalLink; the shared worker sign-in goes.
ALTER TABLE "WorkerStatus"
  DROP COLUMN "session",
  DROP COLUMN "sessionExpiresAt",
  DROP COLUMN "loginState",
  DROP COLUMN "loginRequestedAt",
  DROP COLUMN "loginRequestedBy",
  DROP COLUMN "loginUpdatedAt",
  DROP COLUMN "loginNote";

ALTER TABLE "Reimbursement" ADD COLUMN "filerId" TEXT;
ALTER TABLE "Reimbursement" ADD CONSTRAINT "Reimbursement_filerId_fkey"
  FOREIGN KEY ("filerId") REFERENCES "User"("id") ON DELETE SET NULL ON UPDATE CASCADE;

-- Requests already queued or failing were sent by a PVP under the old shared account;
-- they need someone to send them again under their own CalLink, so nothing files them
-- until then (no filer).

CREATE TABLE "CallinkConnection" (
    "userId" TEXT NOT NULL,
    "calnetId" TEXT NOT NULL,
    "state" TEXT NOT NULL,
    "note" TEXT,
    "duoCode" TEXT,
    "requestedAt" TIMESTAMP(3) NOT NULL,
    "updatedAt" TIMESTAMP(3) NOT NULL,
    "expiresAt" TIMESTAMP(3),
    "checkedAt" TIMESTAMP(3),
    CONSTRAINT "CallinkConnection_pkey" PRIMARY KEY ("userId")
);
ALTER TABLE "CallinkConnection" ADD CONSTRAINT "CallinkConnection_userId_fkey"
  FOREIGN KEY ("userId") REFERENCES "User"("id") ON DELETE CASCADE ON UPDATE CASCADE;

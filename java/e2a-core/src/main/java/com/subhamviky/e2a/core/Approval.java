package com.subhamviky.e2a.core;

/**
 * A second person's decision to let one step of one request act. The service builds it from the
 * decision it has stored for this request, never from the request body, and hands it over with
 * {@link RequestContext#withApproval}. It counts for the named step only, and the person who asked
 * cannot be the person who approves.
 */
public record Approval(String step, String approvedBy, String requestedBy) {

    public Approval {
        if (step == null || step.isBlank()) {
            throw new IllegalArgumentException("an approval names the step it is for");
        }
        if (approvedBy == null || approvedBy.isBlank() || requestedBy == null || requestedBy.isBlank()) {
            throw new GovernanceRefusal("DECIDER_REFUSED", "approval", "an approval needs the approver and the requester", false);
        }
        if (approvedBy.equals(requestedBy)) {
            throw new GovernanceRefusal("DECIDER_REFUSED", "approval", "the requester cannot approve the own request", false);
        }
    }
}

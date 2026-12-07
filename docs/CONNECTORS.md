# Connector onboarding

A connector describes capabilities available to the external MCP-capable host. It does not load code, install an MCP, store credentials, or grant permission by itself. This separation lets Shopify, CRM, calendar, browser, database, filesystem, or future MCP tools become discoverable without modifying the WhatsApp bridge.

## Registration contract

The owner calls `register_agent_connector(confirm=true)` with:

- a stable `connector_name`;
- transport: `mcp`, `api`, `browser`, `database`, `filesystem`, or `other`;
- an endpoint hint that contains no credentials;
- normalized capability names such as `read_products` or `create_order`;
- required scopes;
- availability status and non-secret metadata.

Secret-like metadata keys and credential-bearing endpoint query parameters are rejected. Put secrets only in the connector host's native secret store.

## Agent policy

Requested tools declared during registration are discovery intent, not authorization. The owner creates explicit glob rules with `set_agent_tool_policy(confirm=true)`. Evaluation is deny-dominant, then approval, then allow; no match defaults to approval. Use narrow namespaced patterns:

```text
shopify.read_products       allow
shopify.read_orders         approval
shopify.create_*            approval
shopify.delete_*            deny
*                           approval
```

The external host must call `evaluate_agent_tool_policy` immediately before use and enforce the result. BOB WhatsApp MCP cannot intercept a direct call from the host to another MCP server.

## Adding a connector without core changes

1. Install/configure the connector in the chosen agent host outside this repository.
2. Verify its tools directly with synthetic or read-only evidence.
3. Register only capability metadata in BOB WhatsApp MCP.
4. Add owner rules for the exact logical agent.
5. Exercise read-only calls first.
6. For governed writes, bind a complete payload through the human approval flow.
7. Report usage and record an explicit work evaluation.

A connector is operationally ready only when authentication, scopes, read behavior, write confirmation, error classification, idempotency/reconciliation, and revocation have been proven for that connector. Registry status `available` means the owner declared it discoverable; it is not an automated health check.

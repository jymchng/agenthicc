# Component system phase

## Purpose and scope

Build reusable shared UI components over customized shadcn/ui primitives. Identify patterns that repeat across the site rather than creating one-off implementations for them. The prompt examples include Button, Card, Badge, Input, Select, Dialog, Dropdown, Tabs, Table, Pagination, Navbar, Sidebar, Breadcrumb, EmptyState, LoadingState, and ErrorState. This list is illustrative of the prompt's expected component vocabulary, not a guarantee every site needs every item.

## Transition and acceptance

Call `confirm_component_system(summary)` to hand off the completed shared component library. An empty summary is rejected. The summary should identify the repeated patterns implemented and their reuse/customization over shadcn/ui. A successful tool call advances to `page`; prose cannot advance the state.

The runtime allows at most five attempts, each capped at 30 turns in Yolo mode. If no transition call is received, the runner fails with `component_system phase never called confirm_component_system()`.

## Profile membership and artifacts

The phase-plan definition declares a `component_system` artifact kind, 30 max turns, and membership in static, application, and production profiles. Custom profiles must explicitly include it in canonical plan order. The runner records the transition summary in `ctx.artifacts["component_system"]` and workflow evidence/receipt; no exact project file path is prescribed here.

## Failure and recovery

The default retry edge is `component_system`. Later validation may route back to this phase if it is in the active plan; the evidence plan invalidates this phase's and downstream artifact kinds. An empty summary cannot advance, and failure to call the tool in five attempts yields `FAILED`. The tool accepts a summary and does not itself inspect whether components are truly reused or tested.

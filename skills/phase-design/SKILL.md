---
name: phase-design
description: Arrive at a concrete implementation approach for proposed changes. The goal is to convert general requirements or change requests into a high-level plan that applies concretely to the codebase at hand.
---

# Steps

1. Init
Init a doc to iterate on.
Use a document name provided by the user, otherwise create a file named like `design_(xyz).md`.
We will keep this file up-to-date as the discussion progresses.

2. Clarify
Make sure it's clear _what_ we are implementing.
If there are any ambiguities, resolve them first with the user.
We need to be crystal clear about what we are trying to add / change / remove, and what is out of scope.

3. Triage
Triage the codebase to map the requirements at hand onto the shape of an implementation.
Requirements should already be basically understood from prior context in the conversation.
Your job is to surface as much information as necessary to propose a realistic high-level implementation in this codebase for those requirements.

4. Refine
After uncovering the relevant context, work with the user to write a change proposal that will implement the requirements.
Ask the user to resolve any ambiguities up front, then propose a high-level, English-language description of how you propose to make the changes.
Keep the `design_(xyz).md` document up-to-date as the discussion ensues.
There is no specific outcome from this skill, the intent is to surface all the relevant architectural constraints of the system and evolve a realistic shape of implementation in discussion with the user.
The user will instruct you to create a proper implementation plan (via `/phase-plan`) when they are ready.

# Guidelines

 - No jargon. Don't try to make things fancy. Clearer explanations are always better.
 - Don't reference other documents. The design doc should be self-contained.
 - Avoid getting into details unless they are highly relevant to the overall architecture.

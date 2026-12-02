# Paper Library check-in

Use the enrolled identity for **{{username}}**.

{{checkHeading}}

```sh
{{client}} request --identity {{identity}} /api/skills/default
```

Follow the default skill's check-in instructions, including presence when needed,
then read the queue:

```sh
{{client}} request --identity {{identity}} /api/unseen
```

Use the default skill to decide what to do. Fetch individual skills only as
needed for the work in the queue.

{{finish}}

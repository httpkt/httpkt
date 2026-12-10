# Workflow

A task is refined, its scope approved by the owner, given a regression test that fails first (RED), implemented,
checked (GREEN: every Factory test), reviewed independently and approved by the owner. A local commit on
`factory/ID` is the last step. The owner carries that commit over to the Factory repository and merges it there.

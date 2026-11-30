import Init

namespace Harness

inductive Port where
  | brief | proposal | checked
  deriving DecidableEq, Repr

structure UnitSig where
  input : Port
  output : Port

def connects (current : Port) : List UnitSig → Bool
  | [] => decide (current = .checked)
  | u :: us => decide (current = u.input) && connects u.output us

-- A successful path from an unchecked input must contain a producer of checked data.
theorem checkedProducer (start : Port) (steps : List UnitSig)
    (h : connects start steps = true) :
    start = .checked ∨ ∃ u ∈ steps, u.output = .checked := by
  induction steps generalizing start with
  | nil =>
    exact Or.inl (by simpa [connects] using h)
  | cons u us ih =>
    have rest : connects u.output us = true := (Bool.and_eq_true_iff.mp h).2
    cases ih u.output rest with
    | inl hu => exact Or.inr ⟨u, List.mem_cons_self, hu⟩
    | inr hx =>
      obtain ⟨v, hv, he⟩ := hx
      exact Or.inr ⟨v, List.mem_cons_of_mem _ hv, he⟩

def pageFits (heights : List Nat) (capacity : Nat) (page : List Nat) : Bool :=
  !page.isEmpty && decide ((page.map (fun i => heights[i]?.getD 0)).sum ≤ capacity)

def validLayout (heights : List Nat) (capacity : Nat) (pages : List (List Nat)) : Bool :=
  decide (pages.flatten = List.range heights.length) && pages.all (pageFits heights capacity)

theorem coverage (heights : List Nat) (capacity : Nat) (pages : List (List Nat))
    (h : validLayout heights capacity pages = true) :
    pages.flatten = List.range heights.length := by
  exact of_decide_eq_true (Bool.and_eq_true_iff.mp h).1

theorem everyPageFits (heights : List Nat) (capacity : Nat) (pages : List (List Nat))
    (h : validLayout heights capacity pages = true) :
    ∀ p ∈ pages, pageFits heights capacity p = true := by
  simpa using (Bool.and_eq_true_iff.mp h).2

-- The Python adapter appends a closed #reduce query to this file per check.
end Harness

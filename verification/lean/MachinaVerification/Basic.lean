namespace MachinaVerification

/-- Component-wise prefix over a modeled path (already normalized components). -/
def listPrefix : List String → List String → Bool
  | [], _ => true
  | _ :: _, [] => false
  | x :: xs, y :: ys => (x == y) && listPrefix xs ys

theorem listPrefix_nil (xs : List String) : listPrefix [] xs = true := by
  cases xs <;> simp [listPrefix]

theorem listPrefix_refl (xs : List String) : listPrefix xs xs = true := by
  induction xs with
  | nil => rfl
  | cons x xs ih => simp [listPrefix, ih]

theorem listPrefix_trans {a b c : List String}
    (hab : listPrefix a b = true) (hbc : listPrefix b c = true) :
    listPrefix a c = true := by
  induction a generalizing b c with
  | nil => simp [listPrefix]
  | cons x xs ih =>
      cases b with
      | nil => simp [listPrefix] at hab
      | cons y ys =>
          cases c with
          | nil => simp [listPrefix] at hbc
          | cons z zs =>
              simp only [listPrefix, Bool.and_eq_true] at hab hbc
              have hxy : x = y := beq_iff_eq.mp hab.1
              have hyz : y = z := beq_iff_eq.mp hbc.1
              have hxz : (x == z) = true := beq_iff_eq.mpr (hxy.trans hyz)
              simp [listPrefix, hxz, ih hab.2 hbc.2]

/-- De-duplicate strings while preserving first-seen order. -/
def uniqueStrings (xs : List String) : List String :=
  xs.foldl (fun acc x => if acc.contains x then acc else acc ++ [x]) []

theorem mem_uniqueStrings {x : String} {xs : List String}
    (h : x ∈ uniqueStrings xs) : x ∈ xs := by
  unfold uniqueStrings at h
  have aux : ∀ (ys : List String) (acc : List String),
      x ∈ ys.foldl (fun acc v => if acc.contains v then acc else acc ++ [v]) acc →
        x ∈ acc ∨ x ∈ ys := by
    intro ys
    induction ys with
    | nil =>
        intro acc h
        simp at h
        exact Or.inl h
    | cons y ys ih =>
        intro acc h
        simp only [List.foldl_cons] at h
        have h' := ih (if acc.contains y then acc else acc ++ [y]) h
        cases h' with
        | inl hacc =>
            by_cases hc : acc.contains y = true
            · rw [ite_eq_left hc] at hacc
              exact Or.inl hacc
            · rw [ite_eq_right hc] at hacc
              simp only [List.mem_append, List.mem_singleton] at hacc
              cases hacc with
              | inl hin => exact Or.inl hin
              | inr hy => exact Or.inr (by simp [hy])
        | inr hys => exact Or.inr (by simp [hys])
  have h' := aux xs [] h
  cases h' with
  | inl hnil => simp at hnil
  | inr hxs => exact hxs

theorem boolFalse_of_not_true {b : Bool} (h : ¬ b = true) : b = false := by
  cases b <;> simp_all

theorem any_true_of_mem {α : Type} {p : α → Bool} {x : α} {l : List α}
    (hmem : x ∈ l) (h : p x = true) : l.any p = true := by
  induction l with
  | nil => simp at hmem
  | cons y ys ih =>
      simp only [List.mem_cons] at hmem
      rw [List.any_cons]
      cases hmem with
      | inl hxy => subst hxy; simp [h]
      | inr hys => rw [Bool.or_eq_true]; exact Or.inr (ih hys)

end MachinaVerification

(* SPDX-License-Identifier: Apache-2.0 *)
(* JournalSource is translated from the same HoldFast bytes used in the comparison. *)
From Stdlib Require Import Bool.Bool Arith.PeanoNat Lists.List Lia.
Require Import JournalSource.
Import HoldFast_Journal.

Module JournalProof.

Theorem phase_codes :
  (c_Initialized, c_Integrating, c_Integrated, c_Retiring, c_Complete) = (1, 2, 3, 4, 5) /\
  (c_Retired, c_Retained) = (1, 2).
Proof. split; reflexivity. Qed.

Theorem batch_spec : forall phase agree workers results known,
  f_AcceptBatch phase agree workers results known = true <->
  results = known /\ results <= workers /\
  ((1 <= phase <= 3 /\ results = 0) \/
   (phase = 4 /\ agree = true) \/
   (phase = 5 /\ agree = true /\ results = workers)).
Proof.
  intros. change (f_AcceptBatch phase agree workers results known) with
    (((((phase =? 1) || (phase =? 2) || (phase =? 3)) && (results =? 0)) ||
       (((phase =? 4) || (phase =? 5)) && agree)) &&
     (results =? known) && (results <=? workers) &&
     (negb (phase =? 5) || (results =? workers))).
  repeat first [rewrite andb_true_iff | rewrite orb_true_iff].
  rewrite negb_true_iff, Nat.eqb_neq, !Nat.eqb_eq, Nat.leb_le.
  destruct agree; [assert (true = true) by reflexivity | assert (false <> true) by discriminate]; lia.
Qed.

Theorem result_spec : forall owned disposition path branch valid,
  f_AcceptResult owned disposition path branch valid = true <->
  path = true /\ branch = true /\
  (if owned then disposition = 1 /\ valid = true else disposition = 2).
Proof.
  intros. change (f_AcceptResult owned disposition path branch valid) with
    (path && branch && ((owned && (disposition =? 1) && valid) ||
     (negb owned && (disposition =? 2)))).
  rewrite !andb_true_iff, orb_true_iff, !andb_true_iff, !Nat.eqb_eq.
  destruct owned; cbn; intuition discriminate.
Qed.

(* The comparison counts distinct workers whose path is a key of the results map. *)
Theorem completed_workers : forall (A : Type) (workers keys : list A) recorded agree,
  NoDup workers ->
  (forall x, recorded x = true <-> In x keys) ->
  f_AcceptBatch c_Complete agree (length workers) (length keys)
    (length (filter recorded workers)) = true ->
  agree = true /\ (forall x, In x workers <-> In x keys).
Proof.
  intros A workers keys recorded agree unique member accepted.
  apply batch_spec in accepted. unfold c_Complete in accepted.
  destruct accepted as [coverage [_ [[range _] | [[bad _] | [_ [validated size]]]]]]; try lia.
  assert (length (filter recorded workers) = length workers) as full by lia.
  apply filter_length_forallb in full. rewrite forallb_forall in full.
  assert (incl workers keys) as covered.
  { intros x hx. apply member. now apply full. }
  assert (incl keys workers) as exactKeys.
  { apply NoDup_length_incl; [exact unique | lia | exact covered]. }
  split; [exact validated | intro x; split; [apply covered | apply exactKeys]].
Qed.

(* The installed table carries a diagnostic code. Only zero authorizes acceptance. *)
Theorem batch_code_spec : forall phase delegated agreed workers results known,
  f_BatchCode phase delegated agreed workers results known = 0 <->
  f_AcceptBatch (if phase =? 6 then 1 else phase)
                (delegated || agreed) workers results known = true.
Proof.
  intros. unfold f_BatchCode, f_ShapeCode, f_AcceptBatch, f_CanonicalPhase, c_Legacy, c_Initialized.
  cbv zeta. destruct (f_AcceptShape _ _ _ _ _ _); [easy |].
  repeat match goal with | |- context [if ?b then _ else _] => destruct b end;
    split; discriminate.
Qed.

Theorem direct_diagnostic : forall phase delegated agreed w r k,
  f_ShapeCode phase delegated agreed (r =? 0) (r =? k) (r <=? w) (r =? w) =
  f_BatchCode phase delegated agreed w r k.
Proof. reflexivity. Qed.

(* The representation preserves exactly the comparisons in the postcondition. *)
Theorem batch_shape : forall phase delegated agreed w r k w' r' k',
  (r = 0 <-> r' = 0) -> (r = k <-> r' = k') ->
  (r <= w <-> r' <= w') -> (r = w <-> r' = w') ->
  (f_BatchCode phase delegated agreed w r k = 0 <->
   f_BatchCode phase delegated agreed w' r' k' = 0).
Proof. intros. rewrite !batch_code_spec, !batch_spec. tauto. Qed.

Theorem resume_spec : forall done same,
  f_CanResume done same = true <-> done = true \/ same = true.
Proof. destruct done, same; cbn; intuition discriminate. Qed.

Theorem edit_spec : forall paths message nonblank,
  f_CanEdit paths message nonblank = true <->
  (paths = false /\ message = false) \/
  (paths = true /\ message = true /\ nonblank = true).
Proof. destruct paths, message, nonblank; cbn; intuition discriminate. Qed.

Theorem inspect_spec : forall retiring paths message,
  f_InspectHead retiring paths message = true <->
  retiring = true /\ paths = false /\ message = false.
Proof. destruct retiring, paths, message; cbn; intuition discriminate. Qed.

Theorem reuse_spec : forall retiring paths message same current,
  f_CanReuse retiring paths message same current = true <->
  retiring = true /\ paths = false /\ message = false /\ same = true /\ current = true.
Proof.
  intros. change (f_CanReuse retiring paths message same current)
    with (f_InspectHead retiring paths message && same && current).
  rewrite !andb_true_iff, inspect_spec. tauto.
Qed.

Theorem prefix_spec : forall blocked occupied below last,
  f_PrefixCode blocked occupied below last =
    if andb occupied last then 1
    else if orb blocked (orb occupied (andb last below)) then 2 else 0.
Proof. destruct blocked, occupied, below, last; reflexivity. Qed.

(* Fold the transition over a path of arbitrary depth. Ancestors each
   have a following component. The final node can have descendants too. *)
Fixpoint scan (ancestors : list bool) (blocked occupied below : bool) : nat :=
  match ancestors with
  | nil => f_PrefixCode blocked occupied below true
  | cons here rest =>
      scan rest (f_PrefixCode blocked here true false =? 2) occupied below
  end.

Theorem prefix_scan : forall ancestors blocked occupied below,
  scan ancestors blocked occupied below =
    if occupied then 1
    else if orb blocked (orb (existsb (fun b => b) ancestors) below) then 2 else 0.
Proof.
  induction ancestors as [|a rest IH]; intros blocked occupied below.
  - destruct blocked, occupied, below; reflexivity.
  - cbn [scan existsb]. rewrite IH.
    destruct blocked, a, occupied, below; reflexivity.
Qed.

Theorem branch_spec : forall removing found same current,
  f_BranchCode removing found same current =
    if found then
      if same then (if orb removing current then 1 else 2) else 4
    else if removing then 3 else 0.
Proof. destruct removing, found, same, current; reflexivity. Qed.

Theorem recovery_spec : forall phase present branch,
  f_RecoveryCode phase present branch =
    match phase with
    | 1 => if present then (if branch then 3 else 2) else 4
    | 2 => if present then (if branch then 3 else 2) else (if branch then 1 else 0)
    | 3 => if present then 5 else (if branch then 1 else 0)
    | 4 => if present then 5 else (if branch then 6 else 0)
    | _ => 7
    end.
Proof.
  intros [|[|[|[|[|n]]]]] present branch; destruct present, branch; reflexivity.
Qed.

Theorem remove_permission : forall phase present branch,
  let code := f_RecoveryCode phase present branch in
  code = 2 \/ code = 3 <-> present = true /\ 1 <= phase <= 2.
Proof.
  intros phase present branch. rewrite recovery_spec.
  destruct phase as [|[|[|[|[|n]]]]]; destruct present, branch; cbn; intuition (try discriminate; lia).
Qed.

Theorem prune_permission : forall phase present branch,
  let code := f_RecoveryCode phase present branch in
  code = 1 \/ code = 3 <-> branch = true /\
    ((present = true /\ 1 <= phase <= 2) \/ (present = false /\ 2 <= phase <= 3)).
Proof.
  intros phase present branch. rewrite recovery_spec.
  destruct phase as [|[|[|[|[|n]]]]]; destruct present, branch; cbn; intuition (try discriminate; lia).
Qed.

Theorem event_codes :
  (c_Merged, c_Joined, c_Validated, c_Recorded, c_Settled) = (1, 2, 3, 4, 5) /\
  (c_Prepared, c_Removing, c_Removed, c_Finished) = (1, 2, 3, 4) /\
  (c_BeginRemoval, c_EndRemoval, c_Finalize) = (1, 2, 3).
Proof. repeat split; reflexivity. Qed.

Theorem dispatch_spec : forall phase finish,
  f_Dispatch phase finish =
    match phase with
    | 1 | 2 | 3 | 6 => 1
    | 4 => if finish then 2 else 0
    | 5 => if finish then 3 else 0
    | _ => 0
    end.
Proof. intros [|[|[|[|[|[|[|n]]]]]]] finish; destruct finish; reflexivity. Qed.

Theorem advance_spec : forall phase event agree full,
  f_Advance phase event agree full =
    match phase, event with
    | (1 | 2 | 3 | 6), 1 => 2
    | (1 | 2 | 3 | 6), 2 => 3
    | 3, 3 | 4, (3 | 4) => if agree then 4 else 0
    | 4, 5 => if andb agree full then 5 else 0
    | _, _ => 0
    end.
Proof.
  intros [|[|[|[|[|[|[|p]]]]]]] [|[|[|[|[|[|e]]]]]] agree full;
    destruct agree, full; reflexivity.
Qed.

(* No sequence of merges, worker results or failed validations can reach
   retirement or completion, even if the caller requests a full result set. *)
Definition observation := (nat * bool * bool)%type.
Definition step (phase : nat) (input : observation) :=
  let '(event, agree, full) := input in f_Advance phase event agree full.

Theorem validation_required : forall trace phase,
  phase <= 3 ->
  (forall full, ~In (3, true, full) trace) ->
  fold_left step trace phase <= 3.
Proof.
  induction trace as [|[[event agree] full] rest IH]; intros phase early missing.
  - exact early.
  - cbn [fold_left]. apply IH.
    + unfold step. rewrite advance_spec.
      assert (event <> 3 \/ agree = false).
      { destruct (Nat.eq_dec event 3); [right | now left].
        subst. destruct agree; [exfalso; apply (missing full); now left | reflexivity]. }
      destruct phase as [|[|[|[|p]]]]; try lia.
      all: destruct event as [|[|[|[|e]]]]; destruct agree; cbn; intuition (try discriminate; lia).
    + intros flag found. apply (missing flag). now right.
Qed.

Theorem receipt_step_spec : forall phase event,
  f_AdvanceReceipt phase event =
    match phase, event with
    | (1 | 2), 1 => 2
    | 2, 2 => 3
    | (2 | 3 | 4), 3 => 4
    | _, _ => 0
    end.
Proof. intros [|[|[|[|[|n]]]]] [|[|[|[|m]]]]; reflexivity. Qed.

Theorem ignore_spec : forall source inside same below negated,
  f_AllowIgnore source inside same below negated = true <->
  source = true /\ inside = true /\ same = false /\ below = true /\ negated = false.
Proof.
  destruct source, inside, same, below, negated; cbn; intuition discriminate.
Qed.

Theorem reserved_spec : forall workers output top journal,
  f_ReservedPath workers output top journal = true <->
  workers = true \/ (output = true /\ top = true) \/ (output = true /\ journal = true).
Proof.
  destruct workers, output, top, journal; cbn; intuition discriminate.
Qed.

Theorem incoming_spec : forall merged based single,
  f_IncomingCode merged based single =
    if merged then 0 else if andb single (negb based) then 2 else 1.
Proof. destruct merged, based, single; reflexivity. Qed.

Theorem checkout_spec : forall local stable expected base exact,
  f_CheckoutCode local stable expected base exact =
    if local then
      if stable then
        if expected then
          if base then 0 else if exact then 5 else 4
        else 3
      else 2
    else 1.
Proof. destruct local, stable, expected, base, exact; reflexivity. Qed.

Theorem checkout_permission : forall local stable expected base exact ancestor,
  let code := f_CheckoutCode local stable expected base exact in
  code = 0 \/ (code = 4 /\ ancestor = true) <->
  local = true /\ stable = true /\ expected = true /\
  (base = true \/ (exact = false /\ ancestor = true)).
Proof.
  intros local stable expected base exact ancestor. rewrite checkout_spec.
  destruct local, stable, expected, base, exact, ancestor; cbn; intuition discriminate.
Qed.

Theorem width_spec : forall oid n, f_NameWidth oid n = true <->
  if oid then n = 40 \/ n = 64 else 1 <= n <= 80.
Proof.
  intros [|] n.
  - change (((n =? 40) || (n =? 64)) = true <-> n = 40 \/ n = 64).
    rewrite orb_true_iff, !Nat.eqb_eq. tauto.
  - change (((1 <=? n) && (n <=? 80)) = true <-> 1 <= n <= 80).
    rewrite andb_true_iff, !Nat.leb_le. tauto.
Qed.

Theorem character_spec : forall oid edge c, f_NameChar oid edge c = true <->
  (48 <= c <= 57) \/ (97 <= c <= 102) \/
  (oid = false /\ ((103 <= c <= 122) \/ (edge = false /\ c = 45))).
Proof.
  intros oid edge c. unfold f_NameChar.
  change (f_NameRole c) with
    (if ((48 <=? c) && (c <=? 57)) || ((97 <=? c) && (c <=? 102)) then 3
     else if (103 <=? c) && (c <=? 122) then 2 else if c =? 45 then 1 else 0).
  destruct oid, edge;
    repeat match goal with
    | |- context [if ?b then _ else _] => destruct b eqn:?
    end; cbn;
    repeat match goal with
    | h : (_ || _) = true |- _ => rewrite orb_true_iff in h
    | h : (_ || _) = false |- _ => rewrite orb_false_iff in h
    end; repeat progress (rewrite ?andb_true_iff, ?andb_false_iff, ?Nat.leb_le,
        ?Nat.leb_gt, ?Nat.eqb_eq, ?Nat.eqb_neq in *); intuition (try discriminate; lia).
Qed.

End JournalProof.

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
  intros. unfold f_BatchCode, f_CanonicalPhase, c_Legacy, c_Initialized.
  cbv zeta. destruct (f_AcceptBatch _ _ _ _ _); [easy |].
  repeat match goal with | |- context [if ?b then _ else _] => destruct b end;
    split; discriminate.
Qed.

(* Canonicalizing the counts preserves exactly the comparisons in the postcondition. *)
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

End JournalProof.
